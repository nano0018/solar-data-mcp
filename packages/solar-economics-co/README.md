# solar-data-mcp-economics-co

MCP server with Colombian wholesale-market data from XM SiMEM (no API key) and SUI reference tariffs (datos.gov.co, optional app token):

- `get_precio_bolsa`: hourly spot price (precio de bolsa), COP/kWh.
- `get_precio_contratos_mc`: monthly weighted-average long-term contract price (MC), COP/kWh.
- `get_tarifa_referencia_sui`: historical CU / Cv reference (and optional tarifa por estrato, subsidy %, cargo fijo) from the Superservicios SUI datasets on datos.gov.co. The data stops at 2023-06, so it is a stale fallback; the invoice always wins. Optional `DATOS_GOV_CO_APP_TOKEN` raises the rate limit.
- `estimate_balance_agpe`: CREG 174 de 2021 monthly bill balance and annual savings for an AGPE solar system <= 100 kW (PVWatts production + SiMEM tipo-2 price; needs `NREL_API_KEY`). Pass the CU and Cv from the user's latest invoice (`cu_cop_kwh`, `cv_cop_kwh`, e.g. 900 and 25); if either is missing, `comercializador` (+ `nivel_tension`, `id_mercado`) fills only the missing one from the SUI 2023 reference, declared in `assumptions` and `audit_trail`.
- `estimate_roi_co`: 25-year investment metrics (payback, VPN, TIR, LCOE vs CU) on top of `estimate_balance_agpe`; the user must supply their installation quote (`costo_instalacion_cop` or `costo_cop_por_wp`); optional FNCER renta deduction via `tarifa_renta_pct`; takes the same invoice-or-SUI CU/Cv inputs.
- `get_incentivos_fncer`: static, cited table of Ley 1715 de 2014 / Ley 2099 de 2021 incentives and how `estimate_roi_co` treats each.

Run with `solar-economics-co-mcp`.
