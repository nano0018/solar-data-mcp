"""MCP resources: provenance agents can cite for the SiMEM source."""

from mcp.server.fastmcp import FastMCP

SIMEM_LICENSE = """\
XM S.A. E.S.P. — SiMEM (Sistema de Información del Mercado de Energía Mayorista).

- Access: public API, no key. https://www.simem.co
- Cite "XM SiMEM" and the dataset name reported in every result's source.
"""

COVERAGE = """\
Coverage notes for the solar-economics-co server.

- Precio de bolsa (dataset EC6945): hourly, COP/kWh; PB_Nal, PB_Int, PB_Tie.
- Contratos MC (dataset A8F4C0): monthly weighted-average long-term contract price, COP/kWh.
- Per hour/month the most final settlement version is kept (TXF > TXR > TX3 > TX2 > TX1).
- Requests are chunked to XM limits (31 days hourly, 731 days monthly).
"""


def register(mcp: FastMCP) -> None:
    @mcp.resource("source://simem/license", title="SiMEM data license & citation")
    def simem_license() -> str:
        return SIMEM_LICENSE

    @mcp.resource("source://solar-economics-co/coverage", title="Economics CO coverage & limits")
    def coverage() -> str:
        return COVERAGE
