"""Installation and update adapter on top of ok-script's public plugin entry.

All archive extraction, staging, restart journals, installation and deletion
are delegated to ok-script 3.0.31 public functions.  This module only:

* stores a workshop origin marker in the framework's plugin source file so an
  update can be attributed to the same service and share code;
* gates automatic updates (same origin, same work number, published, plugin
  kind, compatible and strictly higher version);
* keeps local ZIP imports separate from workshop-managed automatic updates.

Nothing here imports or executes plugin code.  A new install is only loaded by
the framework after the user explicitly confirms the risk prompt in the UI.
"""

from __future__ import annotations

import json
import hashlib
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from ok.core.plugins import (
    download_plugin,
    github_asset_source,
    github_release_assets,
    github_repository,
    prepare_local_plugin,
)
from ok.core.plugin_staging import (
    cancel_pending_plugin_change,
    install_or_stage_plugin,
    pending_plugin_changes,
    stage_plugin_delete,
)
from ok.core.script_packager import (
    MANIFEST_FILE,
    get_ok_import_folder,
    scan_import_folders,
    validate_plugin_manifest,
)

from src.workshop_client import (
    PLUGIN_SOURCE_FILE,
    SOURCE_FILE_VERSION,
    Client,
    IntegrityError,
    PreparedWorkshopPackage,
    UnavailableError,
    Work,
    WorkshopError,
    check_plugin_entries,
    normalize_origin,
    version_tuple,
)


class WorkshopInstallError(WorkshopError):
    """An install/update/delete action was refused or failed."""


def read_workshop_record(folder) -> dict | None:
    """Read and validate the workshop record from a plugin folder, if any."""
    path = Path(folder) / PLUGIN_SOURCE_FILE
    try:
        if path.stat().st_size > 4096:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict) or data.get("record") != "workshop"
            or data.get("version") != SOURCE_FILE_VERSION):
        return None
    for key in ("work", "revision"):
        if type(data.get(key)) is not int or data[key] < 1:
            return None
    for key in ("workshop", "plugin", "plugin_version", "sha256"):
        if not isinstance(data.get(key), str) or not data[key]:
            return None
    try:
        normalize_origin(data["workshop"])
    except ValueError:
        return None
    if data["plugin"] != Path(folder).name:
        return None
    if "auto_update" in data and not isinstance(data["auto_update"], bool):
        return None
    data.setdefault("auto_update", False)
    return data


def _scan_import_folders_at(base: Path) -> list[dict]:
    """Scan an injected import directory with the same rules as ok-script.

    ``scan_import_folders()`` always scans the working-directory ``ok_import``;
    this metadata-only copy lets tests use a temporary directory without
    changing the process working directory.  It never imports plugin code.
    """
    if not base.is_dir():
        return []
    blocked = {
        namespace for namespace, change in pending_plugin_changes(str(base)).items()
        if change.get("phase") in {"recovery", "applying"}
    }
    results = []
    for entry in sorted(base.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or entry.name in blocked or not entry.is_dir():
            continue
        manifest_path = entry / MANIFEST_FILE
        if not manifest_path.is_file():
            continue
        try:
            manifest = validate_plugin_manifest(
                json.loads(manifest_path.read_text(encoding="utf-8-sig")), default_id=entry.name,
            )
            if manifest["file_name"] != entry.name:
                continue
        except Exception:
            continue
        results.append({
            "folder": str(entry),
            "file_name": manifest.get("file_name", entry.name),
            "script_name": manifest.get("script_name", entry.name),
            "version": manifest.get("version", ""),
            "tasks": manifest.get("tasks"),
            "custom_tabs": manifest.get("custom_tabs", []),
            "has_features": (entry / "assets" / "coco_annotations.json").exists(),
        })
    return results


class WorkshopInstaller:
    """Workshop installation adapter for one explicitly configured origin."""

    def __init__(self, origin: str, *, import_base=None, app_version: str | None = None):
        self.origin = normalize_origin(origin)
        self.import_base = Path(import_base) if import_base is not None else None
        self._auto_failed: set[tuple] = set()
        if app_version is None:
            from src.config import version
            app_version = version
        self.app_version = str(app_version)

    # -- framework paths ---------------------------------------------------
    def _base(self) -> Path:
        return self.import_base if self.import_base is not None else Path(get_ok_import_folder())

    def _base_arg(self):
        return None if self.import_base is None else str(self.import_base)

    # -- installed state ---------------------------------------------------
    def installed_entries(self) -> dict[str, dict]:
        """Map namespace to installed plugin info plus its workshop record."""
        if self.import_base is None:
            entries = scan_import_folders()
        else:
            entries = _scan_import_folders_at(self.import_base)
        result = {}
        for entry in entries:
            name = entry.get("file_name")
            if not isinstance(name, str) or not name:
                continue
            record = read_workshop_record(entry["folder"])
            result[name] = {
                **entry,
                "record": record,
                "managed": bool(record and record.get("workshop") == self.origin),
            }
        return result

    def pending_changes(self) -> dict[str, dict]:
        return pending_plugin_changes(self._base_arg())

    # -- automatic update gate --------------------------------------------
    def can_auto_update(self, work: Work, installed: dict | None = None) -> bool:
        """True only for the same service, same share code, higher version."""
        if not isinstance(work, Work) or not work.is_plugin:
            return False
        if work.status != "published" or not work.is_compatible(self.app_version):
            return False
        if installed is None:
            installed = self.installed_entries().get(work.id)
        if not isinstance(installed, dict) or not installed.get("managed"):
            return False
        record = installed.get("record")
        if not isinstance(record, dict) or record.get("workshop") != self.origin:
            return False
        if record.get("plugin") != work.id:
            return False
        if record.get("work") != work.number:
            return False
        try:
            installed_version = str(installed.get("version") or record.get("plugin_version") or "")
            if version_tuple(work.version) <= version_tuple(installed_version):
                return False
        except ValueError:
            return False
        if work.id in self.pending_changes():
            return False
        return True

    def consents_auto_update(self, installed: dict | None) -> bool:
        """True when the user explicitly allowed automatic updates for this install."""
        if not isinstance(installed, dict) or not installed.get("managed"):
            return False
        record = installed.get("record")
        return (isinstance(record, dict) and record.get("workshop") == self.origin
                and record.get("auto_update") is True)

    def _select_updates(self, works, *, require_consent: bool) -> dict[str, Work]:
        installed = self.installed_entries()
        pending = self.pending_changes()
        updates: dict[str, Work] = {}
        for work in works:
            if not isinstance(work, Work):
                continue
            entry = installed.get(work.id)
            if not entry:
                continue
            if work.id in pending:
                continue
            if require_consent and not self.consents_auto_update(entry):
                continue
            if not self.can_auto_update(work, entry):
                continue
            current = updates.get(work.id)
            if current is None or version_tuple(work.version) > version_tuple(current.version):
                updates[work.id] = work
        return updates

    def update_candidates(self, works) -> dict[str, Work]:
        """Gate-qualified higher versions offered for a manual update click."""
        return self._select_updates(works, require_consent=False)

    def auto_updates(self, works) -> dict[str, Work]:
        """Gate-qualified updates the user explicitly allowed to auto-apply."""
        return self._select_updates(works, require_consent=True)

    def apply_auto_updates(self, client: Client, works) -> list[dict]:
        """Apply consented automatic updates, keeping the old version on failure.

        A failed (plugin, share code, revision) is not retried automatically in
        this installer session; a later, higher revision may try again.
        """
        if not isinstance(client, Client) or client.origin != self.origin:
            return []
        results: list[dict] = []
        for namespace, work in sorted(self.auto_updates(works).items()):
            key = (work.id, work.number, work.revision)
            if key in self._auto_failed:
                results.append({
                    "namespace": namespace, "action": "update", "ok": False,
                    "restart_required": False, "manual": False, "work": work,
                    "error": "该版本自动更新失败过，已保留旧版本，请确认后手动更新",
                })
                continue
            try:
                outcome = self.update(client, work, automatic=True)
            except Exception as error:  # noqa: BLE001 - any failure keeps the old version
                self._auto_failed.add(key)
                results.append({
                    "namespace": namespace, "action": "update", "ok": False,
                    "restart_required": False, "manual": False, "work": work,
                    "error": str(error),
                })
                continue
            results.append({**outcome, "ok": True, "error": "", "work": work})
        return results

    # -- actions through ok-script ----------------------------------------
    def _check_source(self, prepared, work: Work) -> None:
        if not isinstance(prepared, PreparedWorkshopPackage) or not isinstance(work, Work):
            raise WorkshopInstallError("插件包或作品信息无效")
        source = prepared.source
        if not isinstance(source, dict):
            raise WorkshopInstallError("工坊安装缺少来源记录")
        if (source.get("record") != "workshop" or source.get("version") != SOURCE_FILE_VERSION
                or source.get("workshop") != self.origin):
            raise WorkshopInstallError("插件包来源与当前工坊不符")
        if (source.get("plugin") != work.id or source.get("plugin_version") != work.version
                or source.get("work") != work.number or source.get("revision") != work.revision
                or source.get("sha256") != work.sha256):
            raise WorkshopInstallError("插件包与作品版本信息不一致")

    def install_package(self, prepared, work: Work, *, upgrade: bool = False,
                        auto_update_consent: bool = False) -> dict:
        """Install a verified workshop package via ok-script's public entry.

        ``auto_update_consent`` is recorded as part of the plugin source so the
        public installer persists it with the installation; nothing here
        writes into an installed plugin folder directly.

        The prepared package always gets closed, also on refusal.
        """
        try:
            self._check_source(prepared, work)
            if not work.is_plugin:
                raise UnavailableError("该作品不能作为插件安装")
            if work.status != "published" or not work.is_compatible(self.app_version):
                raise UnavailableError("该版本不可下载")
            base = self._base()
            pending = self.pending_changes()
            if work.id in pending:
                raise WorkshopInstallError("该插件有待处理的变更，请重启后再试")
            installed = self.installed_entries().get(work.id)
            target = base / work.id
            if upgrade:
                if installed is None or not target.is_dir():
                    raise WorkshopInstallError("插件未安装")
                if not self.can_auto_update(work, installed):
                    raise WorkshopInstallError("只有同一工坊、同一分享码的更高版本才会自动更新")
            else:
                if installed is not None or target.exists():
                    raise WorkshopInstallError("同名插件已安装；自动更新仅适用于同一工坊、同一分享码的更高版本")
            try:
                source = dict(prepared.source)
                source["auto_update"] = bool(auto_update_consent)
                result = install_or_stage_plugin(
                    prepared.path, source=source, import_base=self._base_arg(),
                )
            except (ValueError, OSError, IntegrityError) as error:
                raise WorkshopInstallError(f"插件安装失败：{error}") from error
            if not isinstance(result, dict) or "restart_required" not in result:
                raise WorkshopInstallError("插件安装没有返回有效结果")
            return {
                "namespace": result.get("namespace", work.id),
                "folder": result.get("folder"),
                "restart_required": bool(result["restart_required"]),
                "message": str(result.get("message", "")),
                "action": "update" if result["restart_required"] else "install",
                "manual": False,
                "manifest": prepared.manifest,
            }
        finally:
            prepared.close()

    def install(self, client: Client, work: Work, *, auto_update_consent: bool = False) -> dict:
        """Install a new workshop plugin (no automatic takeover of existing ones)."""
        if not isinstance(client, Client) or not isinstance(work, Work):
            raise WorkshopInstallError("插件包或作品信息无效")
        if not work.is_plugin:
            raise UnavailableError("该作品不能作为插件安装")
        if work.status != "published" or not work.is_compatible(self.app_version):
            raise UnavailableError("该版本不可下载")
        pending = self.pending_changes()
        if work.id in pending:
            raise WorkshopInstallError("该插件有待处理的变更，请重启后再试")
        if self.installed_entries().get(work.id) is not None or (self._base() / work.id).exists():
            raise WorkshopInstallError("同名插件已安装；自动更新仅适用于同一工坊、同一分享码的更高版本")
        prepared = client.prepare(work)
        return self.install_package(
            prepared, work, upgrade=False, auto_update_consent=auto_update_consent,
        )

    def update(self, client: Client, work: Work, *, automatic: bool = False) -> dict:
        """Apply a confirmed update, or an automatic one only when consented."""
        if not isinstance(client, Client) or not isinstance(work, Work):
            raise WorkshopInstallError("插件包或作品信息无效")
        if not work.is_plugin:
            raise UnavailableError("该作品不能作为插件安装")
        if client.origin != self.origin:
            raise WorkshopInstallError("插件包来源与当前工坊不符")
        installed = self.installed_entries().get(work.id)
        if installed is None:
            raise WorkshopInstallError("插件未安装")
        if not self.can_auto_update(work, installed):
            raise WorkshopInstallError("只有同一工坊、同一分享码的更高版本才会自动更新")
        if automatic and not self.consents_auto_update(installed):
            raise WorkshopInstallError("未同意自动更新该插件")
        prepared = client.prepare(work)
        return self.install_package(
            prepared, work, upgrade=True,
            auto_update_consent=self.consents_auto_update(installed),
        )

    def delete(self, namespace: str) -> dict:
        """Uninstall a workshop-managed plugin via the public delete staging."""
        if not isinstance(namespace, str) or not namespace:
            raise WorkshopInstallError("插件标识无效")
        installed = self.installed_entries().get(namespace)
        if installed is None:
            raise WorkshopInstallError("插件未安装")
        if not installed.get("managed"):
            raise WorkshopInstallError("只能卸载通过当前工坊安装的插件")
        if namespace in self.pending_changes():
            raise WorkshopInstallError("该插件有待处理的变更，请重启后再试")
        try:
            operation = stage_plugin_delete(namespace, import_base=self._base_arg())
        except (ValueError, OSError) as error:
            raise WorkshopInstallError(f"卸载失败：{error}") from error
        return {
            "namespace": namespace,
            "restart_required": True,
            "message": "删除已排队，重启后生效。",
            "action": "delete",
            "manual": False,
            "operation": operation.get("action") if isinstance(operation, dict) else None,
        }

    def cancel_pending(self, namespace: str) -> None:
        """Cancel a pending (not yet applying) change through ok-script."""
        try:
            cancel_pending_plugin_change(namespace, import_base=self._base_arg())
        except (ValueError, OSError) as error:
            raise WorkshopInstallError(f"无法取消待处理变更：{error}") from error

    def import_local(self, path: str) -> dict:
        """Import a local ZIP/okscript package while keeping ok-script's checks."""
        return import_local_plugin(path, import_base=self._base_arg())


def import_local_plugin(path: str, *, import_base=None) -> dict:
    """Import a local ZIP/okscript package via ok-script's public entry.

    The import is recorded as a manual import (no workshop origin marker), so
    a later automatic update never takes it over.  Nothing is imported or run
    here; the framework validates and extracts the archive.
    """
    source_path = Path(path)
    if source_path.suffix.lower() not in (".zip", ".okscript"):
        raise WorkshopInstallError("请选择 .zip 或 .okscript 插件包")
    if not source_path.is_file():
        raise WorkshopInstallError("找不到插件包文件")
    try:
        prepared = prepare_local_plugin(str(source_path))
    except (ValueError, OSError, zipfile.BadZipFile) as error:
        raise WorkshopInstallError(f"插件包校验失败：{error}") from error
    try:
        manifest = prepared.manifest
        if not isinstance(manifest, dict):
            raise WorkshopInstallError("插件包校验失败：清单无效")
        namespace = manifest.get("file_name")
        if not isinstance(namespace, str) or not namespace or (
                manifest.get("tasks") is None and manifest.get("custom_tabs") is None):
            raise WorkshopInstallError("插件清单缺少任务或页签入口")
        check_plugin_entries(str(prepared.path), manifest)
        if namespace in pending_plugin_changes(import_base):
            raise WorkshopInstallError("该插件有待处理的变更，请重启后再试")
        try:
            result = install_or_stage_plugin(prepared.path, source=None, import_base=import_base)
        except (ValueError, OSError) as error:
            raise WorkshopInstallError(f"插件导入失败：{error}") from error
        return {
            "namespace": result.get("namespace", namespace),
            "folder": result.get("folder"),
            "restart_required": bool(result.get("restart_required")),
            "message": str(result.get("message", "")),
            "action": "update" if result.get("restart_required") else "install",
            "manual": True,
            "manifest": manifest,
        }
    finally:
        prepared.close()


def github_import_assets(repository: str, *, session=None) -> tuple[str, list[dict]]:
    """Read selectable plugin assets from a GitHub repository release.

    Delegates repository parsing and release asset listing to ok-script's
    public GitHub helpers; ``session`` is injectable for offline tests.
    """
    if not isinstance(repository, str) or not repository.strip():
        raise WorkshopInstallError("请输入 GitHub 仓库（owner/repository）")
    try:
        owner, name = github_repository(repository.strip())
        full = f"{owner}/{name}"
        assets = github_release_assets(full, session)
    except ValueError as error:
        raise WorkshopInstallError(f"GitHub 仓库或发布资产无效：{error}") from error
    except Exception as error:  # noqa: BLE001 - transport failures are reported, not raised raw
        raise WorkshopInstallError(f"无法读取 GitHub 发布资产：{error}") from error
    if not isinstance(assets, list) or not assets:
        raise WorkshopInstallError("该 GitHub 仓库没有可导入的插件发布资产")
    return full, assets


def github_import_plugin(asset: dict, *, session=None, import_base=None,
                         repository: str | None = None) -> dict:
    """Download one GitHub release plugin via ok-script's public entry.

    This is a manual import: ok-script records the GitHub repository/tag/asset
    as the plugin source and never a workshop-managed record, so workshop
    automatic updates never take it over.  An existing plugin with the same
    namespace is never replaced by a GitHub import.  Nothing is extracted or
    executed here; ok-script validates the archive and installs/stages it.
    """
    if (not isinstance(asset, dict) or not isinstance(asset.get("url"), str)
            or not isinstance(asset.get("name"), str)):
        raise WorkshopInstallError("GitHub 发布资产无效")
    name = asset["name"]
    if Path(name).name != name or Path(name).suffix.lower() not in (".zip", ".okscript"):
        raise WorkshopInstallError("GitHub 发布资产必须是 .zip 或 .okscript 插件包")
    try:
        source = github_asset_source(asset)
        expected_repository = source["repository"]
    except (ValueError, KeyError, TypeError) as error:
        raise WorkshopInstallError(f"GitHub 发布资产无效：{error}") from error
    if repository is not None:
        try:
            owner, repo_name = github_repository(repository)
        except ValueError as error:
            raise WorkshopInstallError(f"GitHub 仓库无效：{error}") from error
        if f"{owner}/{repo_name}" != expected_repository:
            raise WorkshopInstallError("GitHub 发布资产与所选仓库不一致")
    parsed_url = urlparse(asset["url"])
    url_parts = parsed_url.path.strip("/").split("/")
    if (parsed_url.scheme != "https" or parsed_url.netloc.lower() != "github.com"
            or len(url_parts) < 2
            or f"{url_parts[0]}/{url_parts[1]}".lower() != expected_repository.lower()):
        raise WorkshopInstallError("GitHub 发布资产地址与仓库不一致")
    try:
        prepared = download_plugin(asset, session)
    except Exception as error:  # noqa: BLE001 - URL/size/archive/transport failures
        raise WorkshopInstallError(f"GitHub 插件包下载或校验失败：{error}") from error
    try:
        if not isinstance(prepared.source, dict) or prepared.source != source:
            raise WorkshopInstallError("GitHub 插件包来源与所选发布资产不一致")
        manifest = prepared.manifest
        if not isinstance(manifest, dict):
            raise WorkshopInstallError("GitHub 插件包校验失败：清单无效")
        namespace = manifest.get("file_name")
        if not isinstance(namespace, str) or not namespace or (
                manifest.get("tasks") is None and manifest.get("custom_tabs") is None):
            raise WorkshopInstallError("GitHub 插件清单缺少任务或页签入口")
        version = manifest.get("version")
        if not isinstance(version, str) or not version.strip():
            raise WorkshopInstallError("GitHub 插件清单缺少版本")
        check_plugin_entries(str(prepared.path), manifest)
        digest = hashlib.sha256(Path(prepared.path).read_bytes()).hexdigest()
        if namespace in pending_plugin_changes(import_base):
            raise WorkshopInstallError("该插件有待处理的变更，请重启后再试")
        base = Path(import_base) if import_base is not None else Path(get_ok_import_folder())
        entries = (_scan_import_folders_at(base) if import_base is not None
                   else scan_import_folders())
        if (base / namespace).exists() or any(entry.get("file_name") == namespace for entry in entries):
            raise WorkshopInstallError("同名插件已安装；GitHub 手动导入不会替换现有插件或工坊托管插件")
        try:
            result = install_or_stage_plugin(prepared.path, source=source, import_base=import_base)
        except (ValueError, OSError) as error:
            raise WorkshopInstallError(f"GitHub 插件导入失败：{error}") from error
        if not isinstance(result, dict) or "restart_required" not in result:
            raise WorkshopInstallError("GitHub 插件导入没有返回有效结果")
        return {
            "namespace": result.get("namespace", namespace),
            "folder": result.get("folder"),
            "restart_required": bool(result.get("restart_required")),
            "message": str(result.get("message", "")),
            "action": "update" if result.get("restart_required") else "install",
            "manual": True,
            "source_kind": "github",
            "repository": source["repository"],
            "tag": source.get("tag", ""),
            "version": version,
            "sha256": digest,
            "manifest": manifest,
        }
    finally:
        prepared.close()
