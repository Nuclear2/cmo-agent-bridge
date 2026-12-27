from __future__ import annotations

import hashlib
from importlib.resources import files
from typing import cast

from cmo_agent_bridge import __version__
from cmo_agent_bridge.operations.generated_manifest import OPERATIONS
from cmo_agent_bridge.operations.registry import OPERATION_REGISTRY
from cmo_agent_bridge.protocol.manifest import canonical_manifest_bytes
from cmo_agent_bridge.protocol.runtime import RuntimeSnapshot, revalidate_runtime_snapshot
from cmo_agent_bridge.protocol.lua_delivery import lua_byte_string


_TEMPLATE_NAME = "dispatcher.lua.tmpl"
_HOST_CONTRACT_PREFIX = b"cmo-agent-bridge/host-contract/1\0"
_DEPENDENCY_CONTRACT = (
    b"python==3.12.*\nmcp>=1.28.1,<2\npydantic>=2.12,<3\npsutil>=7.2,<8\ntyper>=0.20,<1\n"
)
_PLACEHOLDERS = {
    b"@@PROTOCOL@@": "protocol",
    b"@@RUNTIME_VERSION@@": "runtime_version",
    b"@@RUNTIME_TAG@@": "runtime_tag",
    b"@@RUNTIME_ASSET_SHA256@@": "runtime_asset_sha256",
    b"@@RELEASE_ID@@": "release_id",
    b"@@OPERATION_MANIFEST_SHA256@@": "operation_manifest_sha256",
}


def _write_selectors() -> bytes:
    """Keep Lua's pre-dispatch rejection evidence in sync with the host contracts."""
    keys: list[str] = []
    for entry in OPERATIONS:
        if entry["target"] != "cmo":
            continue
        if entry["base_class"] in ("mutation", "destructive"):
            keys.append(str(entry["name"]))
        elif entry["base_class"] == "dynamic":
            mapping = cast(dict[str, str | dict[str, str]], entry["resolver_data"])
            for selector, policy in mapping.items():
                kind = policy["class"] if isinstance(policy, dict) else policy
                if kind in ("mutation", "destructive"):
                    keys.append(f"{entry['name']}:{selector}")
    return ",\n".join(f"    [{lua_byte_string(k.encode())}] = true" for k in keys).encode("ascii")


def dispatcher_template_bytes() -> bytes:
    assets = files("cmo_agent_bridge.runtime_assets")
    template = assets.joinpath(_TEMPLATE_NAME).read_bytes()
    # Render one self-contained file for retail Lua. Include all source fragments
    # in the identity so a local helper update also forces a fresh prepare.
    template = template.replace(b"@@PLANNING@@", assets.joinpath("planning.lua.tmpl").read_bytes())
    template = template.replace(
        b"@@WORKFLOWS@@", assets.joinpath("workflows.lua.tmpl").read_bytes()
    )
    return template.replace(b"@@WRITE_SELECTORS@@", _write_selectors())


def create_runtime_snapshot() -> RuntimeSnapshot:
    template = dispatcher_template_bytes()
    host_contract = _HOST_CONTRACT_PREFIX + canonical_manifest_bytes()
    return RuntimeSnapshot.create(
        runtime_version=__version__,
        runtime_asset_sha256=hashlib.sha256(template).hexdigest(),
        operation_manifest_sha256=OPERATION_REGISTRY.manifest_sha256,
        host_contract_sha256=hashlib.sha256(host_contract).hexdigest(),
        dependency_lock_sha256=hashlib.sha256(_DEPENDENCY_CONTRACT).hexdigest(),
    )


def render_dispatcher(snapshot: RuntimeSnapshot) -> bytes:
    validated = revalidate_runtime_snapshot(snapshot)
    rendered = dispatcher_template_bytes()
    for placeholder, field in _PLACEHOLDERS.items():
        value = getattr(validated, field)
        rendered = rendered.replace(placeholder, str(value).encode("ascii"))
    if b"@@" in rendered:
        raise RuntimeError("Lua dispatcher template contains an unresolved placeholder")
    return rendered


def render_end_capture_entrypoint(snapshot: RuntimeSnapshot, output_directory: str) -> bytes:
    """Stable event entrypoint; only prepare changes its release-bound dispatcher target."""
    validated = revalidate_runtime_snapshot(snapshot)
    directory = lua_byte_string(output_directory.replace("\\", "/").encode("utf-8"))
    return (
        f"CMO_AGENT_BRIDGE_END_CAPTURE = {{ output_directory = {directory} }}\n"
        "local ok, result = pcall(ScenEdit_RunScript, "
        f"'CMOAgentBridge/versions/{validated.runtime_tag}/dispatcher.lua')\n"
        "CMO_AGENT_BRIDGE_END_CAPTURE = nil\n"
        "if not ok then print('CMO_AGENT_BRIDGE|END_CAPTURE_FAILED|' .. tostring(result)) end\n"
        "return ok and result ~= false\n"
    ).encode("ascii")
