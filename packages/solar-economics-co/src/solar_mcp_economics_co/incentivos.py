"""Static, cited table of Colombian FNCER tax incentives (Ley 1715 de 2014 as amended)."""

from typing import Any

CITATION = (
    "Ley 1715 de 2014 modificada por la Ley 2099 de 2021, reglamentada por el Decreto 895 "
    "de 2022; certificación UPME (Res. UPME 319 de 2022)"
)
SOURCE_URL = "https://www.upme.gov.co/"
REQUISITO = "certificado UPME"
TAX_WARNING = (
    "Verifique con un asesor tributario: la Ley 2277 de 2022 introdujo límites a algunos "
    "beneficios tributarios y la aplicación depende de la situación del contribuyente."
)

INCENTIVOS: list[dict[str, str]] = [
    {
        "nombre": "Deducción especial en renta",
        "descripcion": (
            "50% del valor de la inversión, deducible de la renta líquida en un período de "
            "hasta 15 años desde el año gravable siguiente a la entrada en operación; la "
            "deducción anual no puede exceder el 50% de la renta líquida del contribuyente."
        ),
        "quien_aplica": "Solo declarantes de renta",
        "requisito": REQUISITO,
        "citation": (
            "Ley 1715 de 2014, art. 11, modificado por la Ley 2099 de 2021; Decreto 895 de 2022"
        ),
        "tratamiento_en_estimate_roi_co": "aplicado en el flujo",
    },
    {
        "nombre": "Exclusión de IVA",
        "descripcion": (
            "Exclusión de IVA en equipos, elementos, maquinaria y servicios nacionales o "
            "importados destinados a la inversión (según lista de la UPME)."
        ),
        "quien_aplica": "Titulares de proyectos FNCER con certificado UPME",
        "requisito": REQUISITO,
        "citation": (
            "Ley 1715 de 2014, art. 12, modificado por la Ley 2099 de 2021; Decreto 895 de 2022"
        ),
        "tratamiento_en_estimate_roi_co": (
            "no aplicado: se asume que el costo ingresado ya es el precio final"
        ),
    },
    {
        "nombre": "Exención de derechos arancelarios",
        "descripcion": (
            "Exención de derechos arancelarios para maquinaria, equipos y materiales "
            "importados destinados a la inversión."
        ),
        "quien_aplica": "Titulares de proyectos FNCER con certificado UPME",
        "requisito": REQUISITO,
        "citation": (
            "Ley 1715 de 2014, art. 13, modificado por la Ley 2099 de 2021; Decreto 895 de 2022"
        ),
        "tratamiento_en_estimate_roi_co": (
            "no aplicado: se asume que el costo ingresado ya es el precio final"
        ),
    },
    {
        "nombre": "Depreciación acelerada",
        "descripcion": "Tasa anual de depreciación de hasta 33,33% para los activos del proyecto.",
        "quien_aplica": "Declarantes de renta con activos del proyecto",
        "requisito": REQUISITO,
        "citation": (
            "Ley 1715 de 2014, art. 14, modificado por la Ley 2099 de 2021; Decreto 895 de 2022"
        ),
        "tratamiento_en_estimate_roi_co": "no aplicado en v1 (beneficio de temporalidad)",
    },
]


def incentivos() -> list[dict[str, Any]]:
    return [dict(item) for item in INCENTIVOS]
