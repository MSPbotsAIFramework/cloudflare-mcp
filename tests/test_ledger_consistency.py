"""The T-725 ledger, the generated table and the runtime registry must agree: every tool name the ledger lists as
done/covered is registered (with the grant), and every generated tool is in the ledger. Guards against a stale
generated_ops.py shadowing the generated_ops/ package (one source only)."""
from pathlib import Path

from cloudflare_mcp.server import build_mcp
from cloudflare_mcp.tools import generated_ops

SNAP = Path(__file__).with_name("ledger_tools.txt")


def _snapshot():
    rows = [ln.split(" ", 3) for ln in SNAP.read_text().splitlines() if ln and not ln.startswith("#")]
    return [(s, m, p, t) for s, m, p, t in rows]


def test_single_source_for_the_ops_table():
    tools = Path(generated_ops.__file__).parent
    assert Path(generated_ops.__file__).name == "__init__.py"
    assert not (tools.parent / "generated_ops.py").exists()


async def test_every_ledger_tool_name_is_registered():
    from fastmcp import FastMCP

    from cloudflare_mcp.server import EXISTING_TOOLS
    from cloudflare_mcp.tools import generated

    reg = dict(await build_mcp(check_grant=lambda n: True).get_tools())
    everything = FastMCP("all")  # the production server registers plain reads only (SERVED); register all four classes here
    generated.register(everything, lambda: None, check_grant=lambda n: True, existing=EXISTING_TOOLS,
                       served=("read", "restricted_read", "write", "high_risk"))
    reg.update(await everything.get_tools())
    snap = _snapshot()
    assert len(snap) > 3000
    missing = [t for _, _, _, t in snap if t not in reg]
    assert not missing, missing[:10]
    done = {t for s, _, _, t in snap if s == "done"}
    generated = {o["name"] for o in generated_ops.OPS}
    assert done == generated  # ledger <-> generated table, both directions
    assert len(generated) == len(generated_ops.OPS)  # names unique


def test_ledger_method_path_match_the_table():
    by = {(o["method"], o["path"]): o["name"] for o in generated_ops.OPS}
    for s, m, p, t in _snapshot():
        if s == "done":
            assert by.get((m, p)) == t, (m, p, t)
