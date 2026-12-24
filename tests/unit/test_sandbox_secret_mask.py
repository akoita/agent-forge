"""The sandbox's own credentials never reach tool output (#753)."""

from __future__ import annotations

import asyncio
import base64

from agent_forge.agent.tool_execution import _masked
from agent_forge.sandbox.base import SECRET_MASK, ExecResult, Sandbox, SandboxConfig
from agent_forge.sandbox.egress_proxy import EgressProxyServer
from agent_forge.tools.base import ToolResult

TOKEN = "per-run-token-abcdefghijklmnop"  # noqa: S105 — a test value


class _PrintingSandbox(Sandbox):
    """Prints whatever it is told, like `cat ~/.m2/settings.xml` would."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._egress_proxy = EgressProxyServer(["example.org"], auth_token=TOKEN)

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Nothing to start."""

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        return ExecResult(exit_code=0, stdout=self.text, stderr=f"proxy {self.text}")

    async def read_file(self, path: str) -> str:
        return self.text

    async def write_file(self, path: str, content: str) -> None:
        """Nothing to write."""

    async def stop(self) -> None:
        """Nothing to stop."""

    async def is_alive(self) -> bool:
        return True


def test_proxy_lists_its_token_in_every_printed_form() -> None:
    proxy = EgressProxyServer(["example.org"], auth_token=TOKEN)
    encoded = base64.b64encode(f"af:{TOKEN}".encode()).decode()
    assert proxy.secret_values == (TOKEN, encoded)
    assert EgressProxyServer(["example.org"]).secret_values == ()


def test_exec_output_masks_the_proxy_password() -> None:
    settings = f"<proxy><username>af</username><password>{TOKEN}</password></proxy>"
    sandbox = _PrintingSandbox(settings)
    result = asyncio.run(sandbox.exec("cat ~/.m2/settings.xml"))
    assert TOKEN not in result.stdout
    assert TOKEN not in result.stderr
    assert f"<password>{SECRET_MASK}</password>" in result.stdout


def test_tool_results_mask_the_proxy_url() -> None:
    sandbox = _PrintingSandbox("")
    url = f"HTTPS_PROXY=http://af:{TOKEN}@127.0.0.1:3128"
    masked = _masked(ToolResult(output=url, error=f"echo {url}", exit_code=1), sandbox)
    assert TOKEN not in masked.output
    assert masked.error is not None
    assert TOKEN not in masked.error
    assert masked.exit_code == 1
    untouched = ToolResult(output="no secret here")
    assert _masked(untouched, sandbox) is untouched
