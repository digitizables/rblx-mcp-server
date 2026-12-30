"""Search, insert, and generate content. Long jobs are started async and polled."""

from __future__ import annotations

import time
from typing import Any

from rblx_mcp_server.errors import EditError, TimeoutError
from rblx_mcp_server.parsers import extract_json, parse_job
from rblx_mcp_server.session import Session

_ASYNC_TOOLS = {
    "generate_mesh",
    "generate_material",
    "generate_procedural_model",
    "generate_texture",
    "generate_scene",
    "generate_avatar",
    "auto_setup_avatar",
}


class AssetService:
    def __init__(self, session: Session, sleep=time.sleep) -> None:
        self.session = session
        self.sleep = sleep

    def search(self, query: str = "", **filters: Any) -> Any:
        arguments = {"query": query, **filters}
        result = self.session.call("search_asset", arguments)
        return extract_json(result.text) if extract_json(result.text) is not None else result.text

    def preview(
        self,
        asset_id: str | int,
        *,
        strip_scripts: bool = True,
        strip_package_links: bool = True,
    ) -> dict[str, Any]:
        """Inspect an asset's hierarchy and executable script/PackageLink risks without parenting it."""
        from rblx_mcp_server.luau_gen import asset_sanitize_program
        from rblx_mcp_server.services.luau import LuauService

        try:
            numeric_id = int(str(asset_id).strip())
        except ValueError as exc:
            raise EditError(f"asset_id must be numeric for preview, got {asset_id!r}") from exc
        code = asset_sanitize_program(
            numeric_id,
            preview_only=True,
            strip_scripts=strip_scripts,
            strip_package_links=strip_package_links,
            undo_name=None,
        )
        payload = LuauService(self.session).run_json(code, datamodel="Edit", allow_unyielding=True)
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise EditError(str(payload.get("error") if isinstance(payload, dict) else payload))
        return payload

    def insert(
        self,
        asset_id: str,
        *,
        name: str | None = None,
        asset_type: str | None = None,
        parent: str | None = None,
        sanitize: bool = False,
        strip_scripts: bool = True,
        strip_package_links: bool = True,
    ) -> str:
        if sanitize:
            import json

            from rblx_mcp_server.luau_gen import asset_sanitize_program
            from rblx_mcp_server.paths import tree_path
            from rblx_mcp_server.services.luau import LuauService

            try:
                numeric_id = int(str(asset_id).strip())
            except ValueError as exc:
                raise EditError(f"asset_id must be numeric when sanitize=True, got {asset_id!r}") from exc
            target_parent = tree_path(parent) or "Workspace"
            code = asset_sanitize_program(
                numeric_id,
                parent_path=target_parent,
                name=name,
                preview_only=False,
                strip_scripts=strip_scripts,
                strip_package_links=strip_package_links,
            )
            payload = LuauService(self.session).run_json(code, datamodel="Edit", allow_unyielding=True)
            if not isinstance(payload, dict) or payload.get("ok") is False:
                raise EditError(str(payload.get("error") if isinstance(payload, dict) else payload))
            return json.dumps(payload, indent=2)
        result = self.session.call(
            "insert_asset",
            {
                "assetId": str(asset_id),
                "assetName": name,
                "assetType": asset_type,
                "parentPath": parent,
            },
        )
        return result.text

    def store_image(self, file_path: str) -> str:
        result = self.session.call("store_image", {"filePath": file_path})
        return result.text

    def generate_material(
        self,
        *,
        material_id: str,
        description: str,
        base_material: str = "Plastic",
        pattern: str = "Regular",
        wait: bool = True,
        timeout: float = 300,
    ) -> Any:
        return self._generate(
            "generate_material",
            {
                "materialId": material_id,
                "materialDescription": description,
                "baseMaterial": base_material,
                "materialPattern": pattern,
            },
            wait=wait,
            timeout=timeout,
        )

    def generate_procedural_model(self, prompt: str, *, image_uri: str | None = None, wait: bool = False, timeout: float = 600, **kwargs: Any) -> Any:
        """Start a procedural model. The tool's own guidance is to run it async.

        Pass ``wait=True`` only when the next step needs the inserted model.
        """
        return self._generate(
            "generate_procedural_model",
            {"prompt": prompt, "attachedImageUri": image_uri, **kwargs},
            wait=wait,
            timeout=timeout,
        )

    def generate_mesh(
        self,
        prompt: str | None = None,
        *,
        wait: bool = False,
        timeout: float = 600,
        **kwargs: Any,
    ) -> Any:
        args: dict[str, Any] = {**kwargs}
        if prompt is not None:
            args["textPrompt"] = prompt
        return self._generate("generate_mesh", args, wait=wait, timeout=timeout)

    def generate_texture(
        self,
        prompt: str | None = None,
        *,
        instance_path: str | None = None,
        hint_image: str | None = None,
        keep_existing_uv: bool | None = None,
        model: str | None = None,
        wait: bool = False,
        timeout: float = 300,
    ) -> Any:
        args: dict[str, Any] = {
            "textPrompt": prompt,
            "instance_path": instance_path,
            "hintImage": hint_image,
            "keepExistingUv": keep_existing_uv,
            "model": model,
        }
        return self._generate("generate_texture", args, wait=wait, timeout=timeout)

    def generate_scene(
        self,
        prompt: str | None = None,
        *,
        images: list[Any] | None = None,
        bounding_box_position: dict[str, Any] | None = None,
        bounding_box_size: dict[str, Any] | None = None,
        use_mesh_gen: bool | None = None,
        wait: bool = False,
        timeout: float = 300,
    ) -> Any:
        args: dict[str, Any] = {
            "textPrompt": prompt,
            "images": images,
            "boundingBoxPosition": bounding_box_position,
            "boundingBoxSize": bounding_box_size,
            "useMeshGen": use_mesh_gen,
        }
        return self._generate("generate_scene", args, wait=wait, timeout=timeout)

    def generate_avatar(
        self,
        prompt: str,
        *,
        avatar_name: str | None = None,
        attached_image_uri: str | None = None,
        pipeline_name: str | None = None,
        dynamic_head: bool | None = None,
        r15_plus: bool | None = None,
        wait: bool = False,
        timeout: float = 420,
    ) -> Any:
        args: dict[str, Any] = {
            "textPrompt": prompt,
            "avatarName": avatar_name,
            "attachedImageUri": attached_image_uri,
            "pipelineName": pipeline_name,
            "dynamicHead": dynamic_head,
            "r15Plus": r15_plus,
        }
        return self._generate("generate_avatar", args, wait=wait, timeout=timeout)

    def generate_animation(
        self,
        *,
        prompt: str | None = None,
        input_asset_id: str | None = None,
        duration: float | None = None,
        timeout: float = 300,
    ) -> Any:
        args: dict[str, Any] = {
            "textPrompt": prompt,
            "inputAssetId": input_asset_id,
            "duration": duration,
        }
        result = self.session.call("generate_animation", args, datamodel="Edit", timeout=timeout)
        parsed = extract_json(result.text)
        return parsed if parsed is not None else result.text

    def generate_animation_from_video(
        self,
        video_path: str,
        *,
        instance_path: str | None = None,
        timeout: float = 300,
    ) -> Any:
        args: dict[str, Any] = {
            "video_path": video_path,
            "instance_path": instance_path,
        }
        result = self.session.call("generate_animation_from_video", args, datamodel="Edit", timeout=timeout)
        parsed = extract_json(result.text)
        return parsed if parsed is not None else result.text

    def segment_mesh(
        self,
        parts: list[str],
        *,
        instance_path: str | None = None,
        timeout: float = 300,
    ) -> Any:
        args: dict[str, Any] = {"parts": parts, "instance_path": instance_path}
        result = self.session.call("segment_mesh", args, timeout=timeout)
        parsed = extract_json(result.text)
        return parsed if parsed is not None else result.text

    def auto_setup_avatar(
        self,
        *,
        instance_path: str | None = None,
        setup_type: str | None = None,
        r15_plus: bool | None = None,
        wait: bool = False,
        timeout: float = 420,
        **kwargs: Any,
    ) -> Any:
        args: dict[str, Any] = {
            "instance_path": instance_path,
            "setup_type": setup_type,
            "r15_plus": r15_plus,
            **kwargs,
        }
        return self._generate("auto_setup_avatar", args, wait=wait, timeout=timeout)

    def wait_job(self, job_id: str, *, timeout: float = 600) -> dict:
        """Poll wait_job_finished until the job ends or ``timeout`` seconds pass.

        Each call is capped near 45 seconds for external clients, so this loops.
        """
        deadline = time.monotonic() + timeout
        last = ""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Job {job_id} was still running after {timeout:.0f}s. Last status: {last}")
            slice_timeout = min(60, max(5, remaining))
            result = self.session.call("wait_job_finished", {"jobId": job_id, "timeout": min(45, remaining)}, timeout=slice_timeout)
            status = parse_job(result.text)
            last = status.status
            if status.status in {"Completed", "Failed", "Cancelled"}:
                return {"status": status.status, "job_id": job_id, "text": result.text}
            self.sleep(1.0)

    def _generate(self, tool: str, arguments: dict, *, wait: bool, timeout: float) -> Any:
        if tool in _ASYNC_TOOLS:
            arguments = {**arguments, "async": True}
        result = self.session.call(tool, arguments, timeout=90 if tool in _ASYNC_TOOLS else timeout)
        if not wait or tool not in _ASYNC_TOOLS:
            return extract_json(result.text) if extract_json(result.text) is not None else result.text
        payload = extract_json(result.text)
        job_id = None
        if isinstance(payload, dict):
            job_id = payload.get("jobId") or payload.get("job_id")
        if not job_id:
            found = parse_job(result.text)
            job_id = found.job_id
        if not job_id:
            raise EditError(f"{tool} was started async but the result had no jobId:\n{result.text[:500]}")
        return self.wait_job(str(job_id), timeout=timeout)
