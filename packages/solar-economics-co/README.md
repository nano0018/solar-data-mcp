# solar-data-mcp-economics-co

MCP server with Colombian wholesale-market data from XM SiMEM (no API key):

- `get_precio_bolsa`: hourly spot price (precio de bolsa), COP/kWh.
- `get_precio_contratos_mc`: monthly weighted-average long-term contract price (MC), COP/kWh.
- `estimate_balance_agpe`: CREG 174 de 2021 monthly bill balance and annual savings for an AGPE solar system <= 100 kW (PVWatts production + SiMEM tipo-2 price; needs `NREL_API_KEY`, and the user's CU and Cv from their invoice).
- `estimate_roi_co`: 25-year investment metrics (payback, VPN, TIR, LCOE vs CU) on top of `estimate_balance_agpe`; the user must supply their installation quote (`costo_instalacion_cop` or `costo_cop_por_wp`); optional FNCER renta deduction via `tarifa_renta_pct`.
- `get_incentivos_fncer`: static, cited table of Ley 1715 de 2014 / Ley 2099 de 2021 incentives and how `estimate_roi_co` treats each.

Run with `solar-economics-co-mcp`.
