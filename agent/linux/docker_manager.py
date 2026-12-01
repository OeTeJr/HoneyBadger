import asyncio
import os
import logging
from typing import Callable, List, Dict, Any, Optional

logger = logging.getLogger("honeybadger.agent.docker")

class DockerManager:
    def __init__(self, socket_path: str = "/var/run/docker.sock"):
        self.socket_path = socket_path
        self.client = None
        self._init_client()

    def _init_client(self):
        if os.path.exists(self.socket_path) or os.name == 'nt':
            try:
                import docker
                self.client = docker.DockerClient(base_url=f"unix://{self.socket_path}" if os.name != 'nt' else "npipe:////./pipe/docker_engine")
                logger.info("Docker SDK client successfully connected.")
            except Exception as e:
                logger.warning(f"Docker client could not be initialized: {e}")
                self.client = None
        else:
            self.client = None

    def is_available(self) -> bool:
        return self.client is not None

    async def scan_updates(self) -> List[Dict[str, Any]]:
        """Scans running containers for image updates against local daemon and remote registries."""
        if not self.is_available():
            return []

        def _do_scan():
            updates = []
            try:
                containers = self.client.containers.list()
                for c in containers:
                    # Skip containers without a named image tag (e.g. raw sha or local dev)
                    image_tag = None
                    if c.image.tags:
                        image_tag = c.image.tags[0]
                    else:
                        cfg_img = c.attrs.get("Config", {}).get("Image", "")
                        if cfg_img and not cfg_img.startswith("sha256:"):
                            image_tag = cfg_img

                    if not image_tag or "<none>" in image_tag:
                        continue

                    # 1. Check if a newer image with this tag has already been pulled locally
                    is_newer_locally = False
                    latest_local = None
                    try:
                        latest_local = self.client.images.get(image_tag)
                        if latest_local and latest_local.id != c.image.id:
                            is_newer_locally = True
                    except Exception:
                        pass

                    if is_newer_locally and latest_local:
                        updates.append({
                            "id": f"{c.name}:{image_tag}",
                            "name": f"{c.name} ({image_tag})",
                            "current_version": c.image.id[:19],
                            "new_version": latest_local.id[:19],
                            "category": "docker"
                        })
                        continue

                    # 2. Inspect remote registry digest via Docker Engine API
                    try:
                        dist = self.client.api.inspect_distribution(image_tag)
                        remote_digest = dist.get("Descriptor", {}).get("digest")
                        if remote_digest:
                            local_digests = c.image.attrs.get("RepoDigests", [])
                            # If remote digest does NOT match any local digest, a real update is available!
                            matches_local = any(remote_digest in ld for ld in local_digests)
                            if not matches_local:
                                updates.append({
                                    "id": f"{c.name}:{image_tag}",
                                    "name": f"{c.name} ({image_tag})",
                                    "current_version": c.image.id[:19],
                                    "new_version": remote_digest[:19],
                                    "category": "docker"
                                })
                    except Exception as ex:
                        # Registry unreachable, rate limited or private authentication needed
                        logger.debug(f"Skipping remote registry check for container {c.name} ({image_tag}): {ex}")

            except Exception as e:
                logger.error(f"Error checking docker updates: {e}")
            return updates

        return await asyncio.to_thread(_do_scan)

    async def update_container(
        self,
        target: str,
        task_id: str,
        progress_callback: Callable[[int, str, str, bool], Any]
    ):
        """
        Pulls image with stream=True, computes exact layer byte percentages,
        and safely recreates container with original configuration.
        """
        if not self.is_available():
            await progress_callback(0, "Docker Daemon nicht erreichbar.", "failed", False)
            return

        container_name = target.split(":")[0]

        await progress_callback(5, f"Analysiere Container-Konfiguration für '{container_name}'...", "running", False)

        try:
            # 1. Inspect existing container
            def _get_config():
                try:
                    c = self.client.containers.get(container_name)
                    attrs = c.attrs
                    cfg = {
                        "container": c,
                        "image_name": attrs["Config"]["Image"],
                        "env": attrs["Config"].get("Env", []),
                        "cmd": attrs["Config"].get("Cmd"),
                        "entrypoint": attrs["Config"].get("Entrypoint"),
                        "labels": attrs["Config"].get("Labels", {}),
                        "ports": attrs["HostConfig"].get("PortBindings", {}),
                        "binds": attrs["HostConfig"].get("Binds", []),
                        "restart_policy": attrs["HostConfig"].get("RestartPolicy", {}),
                        "network_mode": attrs["HostConfig"].get("NetworkMode", "default")
                    }
                    return cfg
                except Exception as ex:
                    return None

            cfg = await asyncio.to_thread(_get_config)
            if not cfg:
                await progress_callback(0, f"Container '{container_name}' nicht gefunden.", "failed", False)
                return

            image_name = cfg["image_name"]
            await progress_callback(10, f"Starte Image-Pull für '{image_name}'...", "running", False)

            # 2. Pull with byte-level progress calculation across all layers
            def _pull_stream():
                layers: Dict[str, Dict[str, int]] = {}
                pull_gen = self.client.api.pull(image_name, stream=True, decode=True)
                for chunk in pull_gen:
                    layer_id = chunk.get("id")
                    status = chunk.get("status", "")
                    progress_detail = chunk.get("progressDetail", {})

                    if layer_id and "current" in progress_detail and "total" in progress_detail:
                        layers[layer_id] = {
                            "current": progress_detail["current"],
                            "total": progress_detail["total"]
                        }

                    total_bytes = sum(l["total"] for l in layers.values() if l["total"] > 0)
                    curr_bytes = sum(l["current"] for l in layers.values())

                    pct = 15
                    if total_bytes > 0:
                        pct = 15 + int((curr_bytes / total_bytes) * 65)  # 15% to 80%
                        pct = min(80, max(15, pct))

                    msg = f"Layer {layer_id or ''}: {status} ({curr_bytes // 1048576} MB / {total_bytes // 1048576} MB)" if total_bytes > 0 else f"{status} {layer_id or ''}"
                    yield pct, msg

            # Run pull stream generator in executor while reporting progress
            def _run_pull():
                updates = []
                for p, m in _pull_stream():
                    updates.append((p, m))
                return updates

            # Async bridge for pull
            last_pct = 15
            for pct, msg in await asyncio.to_thread(lambda: list(_pull_stream())):
                if pct > last_pct:
                    last_pct = pct
                    await progress_callback(pct, msg, "running", False)

            await progress_callback(85, "Image erfolgreich gezogen. Stoppe alten Container...", "running", False)

            # 3. Stop old container
            old_container = cfg["container"]
            await asyncio.to_thread(old_container.stop, timeout=10)

            await progress_callback(90, "Erstelle neuen Container mit bestehenden Einstellungen...", "running", False)

            # 4. Remove old container and recreate
            await asyncio.to_thread(old_container.remove)

            # 5. Create & start new container
            def _recreate():
                return self.client.containers.run(
                    image=image_name,
                    name=container_name,
                    detach=True,
                    environment=cfg["env"],
                    command=cfg["cmd"],
                    entrypoint=cfg["entrypoint"],
                    labels=cfg["labels"],
                    ports=cfg["ports"],
                    volumes=cfg["binds"],
                    restart_policy=cfg["restart_policy"],
                    network_mode=cfg["network_mode"]
                )

            new_c = await asyncio.to_thread(_recreate)

            await progress_callback(
                100,
                f"Container '{container_name}' erfolgreich aktualisiert (ID: {new_c.id[:12]}).",
                "success",
                False
            )

        except Exception as e:
            logger.error(f"Container update failed: {e}")
            await progress_callback(0, f"Docker Fehler: {str(e)}", "failed", False)
