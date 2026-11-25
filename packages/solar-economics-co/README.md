# solar-data-mcp-economics-co

MCP server with Colombian wholesale-market data from XM SiMEM (no API key):

- `get_precio_bolsa`: hourly spot price (precio de bolsa), COP/kWh.
- `get_precio_contratos_mc`: monthly weighted-average long-term contract price (MC), COP/kWh.
- `estimate_balance_agpe`: CREG 174 de 2021 monthly bill balance and annual savings for an AGPE solar system <= 100 kW (PVWatts production + SiMEM tipo-2 price; needs `NREL_API_KEY`, and the user's CU and Cv from their invoice).

Run with `solar-economics-co-mcp`.
