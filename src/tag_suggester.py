"""Sugeridor automático de tags.

Aplica reglas keyword → tag_code mirando concepto + observaciones + importe + tipo.
Las sugerencias se guardan con tag_status='sugerido' (pendientes de aprobación)
para que el usuario pueda confirmarlas o rechazarlas desde la UI.
"""
from __future__ import annotations

import re
import sqlite3
from typing import Iterable


# (regex, tag_code) — el orden importa: la PRIMERA que matchee gana.
# Reglas más específicas arriba.
RULES: list[tuple[str, str]] = [
    # ===== INGRESOS (parent — el subtag específico Nómina Alba vs Franco lo
    #       asigna el usuario manualmente porque depende de la empresa) =====
    (r"\bn[oó]mina\b|\bsalario\b|\bsueldo\b|\babono nomina\b|\babono n[óo]mina\b|abono.*nomina", "INGRESOS"),
    (r"\bdevoluci[oó]n\b|\bdevoluc\b|\bingreso\b|\bdividendos?\b|\bintereses?\b", "INGRESOS"),

    # ===== SUSCRIPCIONES (subtag específico cuando se reconoce el servicio) =====
    (r"\bspotify\b",                                              "SUB_SPOTIFY"),
    (r"\bnetflix\b",                                              "SUB_NETFLIX"),
    (r"\bapple ?music\b|\bapplemusic\b",                          "SUB_APPLE_MUSIC"),
    (r"\bicloud\b|apple\.com.*icloud",                            "SUB_ICLOUD"),
    (r"\bdisney ?\+?\b|disneyplus",                               "SUB_DISNEY"),
    (r"\bdazn\b",                                                 "SUB_DAZN"),
    (r"youtube ?premium",                                         "SUB_YOUTUBE"),
    (r"\bchatgpt\b|\bopen ?ai\b",                                 "SUB_CHATGPT"),
    (r"\bgemini\b",                                               "SUB_GEMINI"),
    (r"\bclaude\b|\banthropic\b",                                 "SUB_CLAUDE"),
    (r"\bamazon ?prime\b|\bprime ?video\b",                       "SUB_AMAZON_PRIME"),
    # Otros servicios de suscripción genéricos
    (r"\bhbo\b|\bapple\b|\bapp ?store\b|\bitunes\b|apple one",    "SUSCRIPCIONES"),
    (r"\bgoogle\b|\bgoogle ?one\b|\bgoogle ?play\b",              "SUSCRIPCIONES"),
    (r"\bperplexity\b|\bmidjourney\b",                            "SUSCRIPCIONES"),
    (r"\badobe\b|\bcanva\b|\bfigma\b|\bnotion\b|\bdropbox\b|\bgithub\b|\bcursor\b", "SUSCRIPCIONES"),
    (r"\boffice ?365\b|\bmicrosoft\b|\bonedrive\b",               "SUSCRIPCIONES"),
    (r"\bduolingo\b|\bbabbel\b|\baudible\b|\bkindle\b",           "SUSCRIPCIONES"),

    # ===== SUMINISTROS DEL HOGAR (subtags específicos) =====
    (r"\bendesa\b|\biberdrola\b|\bnaturgy\b.*luz|\bholaluz\b|\boctopus energy\b|electricidad", "SUMINISTRO_LUZ"),
    (r"\brepsol gas\b|naturgy\b.*gas|\btotalenergies gas\b|gas natural", "SUMINISTRO_GAS"),
    (r"\bagbar\b|\baigues\b|\baguas?\b|\bcanal de isabel\b|\bemasesa\b|\bemasagra\b", "SUMINISTRO_AGUA"),
    (r"\bmovistar\b|\bvodafone\b|\borange\b|\byoigo\b|\bmasm[oó]vil\b|\bm[aá]sm[oó]vil\b|\bjazztel\b|\bpepephone\b|\bo2\b|\bsimyo\b|\blowi\b|\bdigi\b|\bfibra\b|\binternet\b|\btelef[oó]nica\b", "WIFI"),
    # Fallback genérico
    # Fallback genérico: si menciona naturgy/totalenergies sin pista de luz/gas
    # asumimos luz (el más común en hogares).
    (r"\bnaturgy\b|\btotalenergies\b", "SUMINISTRO_LUZ"),

    # ===== TRANSPORTE (subtags T-Mobilitat y Taxi cuando se reconoce) =====
    (r"\btmb\b|transports? metropolitans?|tmobi(litat)?|t-?mobi|mobilitat|app ?mobilitat", "T_MOBILITAT"),
    (r"\buber\b(?! ?eats)|\bcabify\b|\bbolt\b|free ?now|\btaxi\b", "TAXI"),
    # Fallback transporte genérico
    (r"\brenfe\b|\bavlo\b|\bouigo\b|\biryo\b|cercan[ií]as|\bfgc\b|\bmetro\b|\batm\b", "TRANSPORTE"),
    (r"\bbicing\b|donkey ?republic|\bbird\b|\blime\b", "TRANSPORTE"),
    (r"\bbus(?! transit)\b|autob[uú]s|aerob[uú]s|tmb bus transit", "TRANSPORTE"),
    (r"aeropuerto|\bvueling\b|\bryanair\b|\biberia\b|\baena\b", "TRANSPORTE"),

    # ===== GASOLINA (carburante exclusivamente) =====
    (r"\brepsol\b|\bcepsa\b|\bshell\b|\bgalp\b|\bbp gasol|\bbp\b\s|gasolinera|combustible|gasoil|gas[oó]leo|di[eé]sel|esclat\s?oil|esclatoil|petr[oó]leo|\bavia\b|\bplenoil\b", "GASOLINA"),

    # ===== COCHE (subtags específicos) =====
    (r"parking|aparcamiento|\baparc\b|aparc\s|\bsaba\b|\bbsm\b|empark|interparking|b:sm|parquing|expramblag|aparc diagonal|peaje|autopista|via ?t\b|bip ?drive|t[uú]nel|tunel|tunelspan|vallvidrera", "PARKING"),
    (r"\bitv\b|\btaller\b|neum[aá]ticos?|\baurgi\b|\bnorauto\b|revisi[oó]n coche|mec[aá]nico", "REVISION_MECANICO"),
    (r"seguro coche|seguro auto|seguro vehiculo", "SEGURO_COCHE"),
    (r"impuesto.*circulaci|impuesto.*veh[ií]culo|\biae\b.*coche", "IMPUESTO_CIRCULACION"),
    (r"pr[eé]stamo.*coche|cuota.*coche|\brent ?a ?car\b", "PRESTAMO_COCHE"),

    # ===== SUPERMERCADO (compra de comida / hogar para llevar a casa) =====
    (r"\bmercadona\b|\bcarrefour\b|\blidl\b|\baldi\b|\bconsum\b|\bcaprabo\b|\bcondis\b|\bbon\s?[aà]rea\b|\bbonarea\b|\balcampo\b|\beroski\b|\bsupermercado\b|\bcorte ingl[eé]s.*supermer", "SUPERMERCADO"),
    (r"\bdia\b(?:\s|$)|\bdia ?market\b|\bsupercor\b|\bahorramas\b|\bsanchez romero\b|\bmaxi ?d[ií]a\b|\bbm complex\b", "SUPERMERCADO"),
    (r"\bpanader[ií]a\b|\bpaster[ií]a\b|\bcarnicer[ií]a\b|\bfruter[ií]a\b|\bvinoteca\b|\bcharcuter[ií]a\b|\bpescader[ií]a\b", "SUPERMERCADO"),
    (r"\balimentaci[oó]n\b|\balimentaci\b", "SUPERMERCADO"),

    # ===== RESTAURANTES / DELIVERY → Ocio (parent). El subtag específico
    # (Salidas Franco / Alba / Conjuntas / Oficina) lo decide el usuario
    # porque depende del contexto social. =====
    (r"\bglovo\b|\buber ?eats\b|\bjust ?eat\b|\bdeliveroo\b|\bgorillas\b|\bgetir\b", "OCIO"),
    (r"\brestaurant\w*|\bpizzer[ií]a\b|\bcafeter[ií]a\b|\bcafe\b|\bbar (?!automat)|\btapas\b|\bbrunch\b", "OCIO"),
    (r"\bmcdonald\w*|\bburger ?king\b|\bkfc\b|\btelepizza\b|\bdomin[oó]\b|\bpans?\b|\bgranier\b|\bsubway\b|\b100 ?montaditos\b|\btim hortons\b|\bstarbucks\b", "OCIO"),
    (r"\bchiringuito\b|\bterraza\b|\btasca\b|\bvermut\b", "OCIO"),

    # ===== PSICÓLOGA / terapia (más específico, gana antes que SALUD) =====
    (r"\bpsic[oó]log\w*|\bpsicolog[ií]a\b|\bpsiquiatr\w*|\bterapia\b|\bterapeut\w*|\bcoach\b", "PSICOLOGA"),

    # ===== GIMNASIO / DEPORTE =====
    (r"\bgimnasio\b|\bcrossfit\b|\byoga\b|\bpilates\b|\bdkv ?fit\b|\bbasic ?fit\b|\bmcfit\b|\baltafit\b|\bfitness\b|\bsynergym\b|\bvivagym\b|\bo2 ?centro\b|\banytime ?fitness\b", "GIMNASIO"),
    (r"\bdecathlon\b|\bsprinter\b|\bjd sports\b|ropa deportiv", "ROPA_DEPORTIVA"),
    (r"\bbicicleta\b|\bbici(?!ng)\b|ciclismo|\bbtt\b|\bmtb\b", "BICICLETA"),
    (r"\bcursa\b|\bcursas\b|\bmarat[oó]n\b|\b10k\b|carrera popular|trail running", "CURSAS"),

    # ===== SALUD (subtags específicos) =====
    (r"\bfarmacia\b|\bparafarmacia\b|\bbotica\b|medicament|farmac[eé]utic", "MEDICAMENTOS"),
    (r"\badeslas\b|\bsanitas\b|\bdkv\b|\bmapfre salud\b|\baseguradora salud\b|\bcaser salud\b|\baxa salud\b|seguro m[eé]dico|seguro salud", "SEGURO_MEDICO"),
    (r"\bdentista\b|odontolog|cl[ií]nica dental", "DENTISTA"),
    (r"\brinoplast\w*|cirug[ií]a est[eé]tica|cirug[ií]a nasal", "RINOPLASTIA"),
    (r"nutricion", "NUTRICIONISTA"),
    # Fallback salud
    (r"\b[oó]ptica\b|\bhospital\b|\bcl[ií]nica\b|\bmedico\b|\bm[eé]dic", "SALUD"),

    # ===== OCIO =====
    (r"\bcine\b|\bteatro\b|\bconcierto\b|\bfestival\b|\bmuseo\b|\bsteam\b|\bnintendo\b|\bplaystation\b|\bxbox\b", "OCIO"),
    (r"\bhotel\b|\bbooking\b|\bairbnb\b|\bagoda\b|\bhostal\b|\btrivago\b|\bexpedia\b", "OCIO"),
    (r"\bdecathlon\b|\bsprinter\b|\bjd sports\b", "OCIO"),

    # ===== ROPA / calzado / moda =====
    (r"\bprimark\b|\bzara\b|\bh&m\b|\bbershka\b|\bstradivarius\b|\bpull ?and ?bear\b|\bmango\b|\bspringfield\b|\boysho\b|\buterqüe\b|\buterque\b|\bmassimo dutti\b", "ROPA"),
    (r"\bzalando\b|klarna.*zalando|klarna\*zalando|\bvans\.es\b|klarna\*vans|\basos\b|\bshein\b|\bnike\b(?!.*plus)|\badidas\b|\bnew balance\b|\bconverse\b|\bpuma\b|\bvans\b|\btimberland\b|\bclarks\b", "ROPA"),
    (r"\btendam\b|\bcortefiel\b|\bwomen ?secret\b|\bcalzedonia\b|\bintimissimi\b|\boysho\b", "ROPA"),
    (r"\bklarna\b", "ROPA"),  # fallback: pagos a través de Klarna suelen ser compras online de ropa

    # ===== HOGAR (subtags específicos) =====
    (r"\balquiler\b|\bhipoteca\b", "ALQUILER"),
    (r"\bikea\b|\bleroy ?merlin\b|\bbauhaus\b|\bbrico ?depot\b|\bbrico ?marche\b|\baki\b|\bferreter[ií]a\b", "OBJETOS_CASA"),
    (r"\bamazon\b(?!.*prime)|\baliexpress\b|\bebay\b|\bel corte ingl[eé]s\b|\bcorteingles\b", "OBJETOS_CASA"),
    (r"\bcomunidad de propietarios?\b|\bibi\b(?!ce)|\bibi$|\blimpieza\b|\bdroguer[ií]a\b|\bmercadona limpieza\b", "HOGAR"),

    # NOTA: COMIDAS, OTROS, SUMINISTROS y TRABAJO han sido eliminados como
    # tags genéricos por el usuario. Transferencias, Bizum, PayPal y otros
    # movimientos genéricos NO se auto-sugieren — el usuario los etiqueta
    # manualmente. Las únicas reglas que quedan apuntan a tags existentes.
    (r"el camp.*jaume|d'en jaume", "OCIO"),
]

_COMPILED: list[tuple[re.Pattern, str]] = [
    (re.compile(p, re.IGNORECASE), code) for p, code in RULES
]


# Cuando una regla solo matchea con el parent, asignamos también este subtag
# como sugerencia inicial. El usuario lo cambiará si no le cuadra. Solo
# definimos defaults donde hay un subtag "más probable" en la práctica.
#
# Criterio (mi juicio):
#   OCIO     → SALIDAS_CONJUNTAS: la mayoría de las salidas son conjuntas
#   COCHE    → OTROS_COCHE: cajón de sastre para gastos no específicos
#   DEPORTE  → GIMNASIO: el subtag con más probabilidad en gastos deportivos
#   SALUD    → MEDICAMENTOS: el más frecuente de los subtags de Salud
#
# No definimos default para:
#   - INGRESOS (Alba vs Franco no se puede deducir del concepto)
#   - ROPA (Alba vs Franco)
#   - SUSCRIPCIONES (cada servicio tiene su subtag específico via reglas)
#   - HOGAR (subtags muy específicos: Supermercado, Suministros, etc.)
#   - TRANSPORTE (Taxi vs T-Mobilitat)
#   - OFICINA_ALBA/FRANCO (Comidas vs Transporte)
DEFAULT_SUBTAG_POR_PARENT: dict[str, str] = {
    "OCIO":    "SALIDAS_CONJUNTAS",
    "COCHE":   "OTROS_COCHE",
    "DEPORTE": "GIMNASIO",
    "SALUD":   "MEDICAMENTOS",
}


def sugerir_tag_code(
    concepto: str,
    observaciones: str | None,
    importe: float,
    tipo: str | None,
) -> str | None:
    """Devuelve el tag_code sugerido o None si no encaja con ninguna regla.

    Prioridad: si el importe es positivo y el texto sugiere nómina/ingreso →
    INGRESOS antes que las demás reglas.
    """
    text = f"{concepto or ''} {observaciones or ''} {tipo or ''}".strip()
    if not text:
        return None

    # Caso especial: importes positivos con keywords de ingreso ganan antes de "transfer"
    if importe > 0:
        for kw in ("nomin", "salario", "sueldo", "abono nomina", "abono nómina",
                   "devoluc", "intereses", "dividendos"):
            if kw in text.lower():
                return "INGRESOS"

    for pattern, code in _COMPILED:
        if pattern.search(text):
            return code
    return None


def aplicar_sugerencias(
    conn: sqlite3.Connection,
    cuenta_id: int | None = None,
    solo_sin_tag: bool = True,
    incluir_sugeridos: bool = False,
) -> dict:
    """Recorre transacciones (filtradas) y aplica sugerencias.

    Args:
        cuenta_id: si se pasa, solo esa cuenta. Si None, todas.
        solo_sin_tag: si True, solo procesa transacciones con tag_id IS NULL.
        incluir_sugeridos: si True, también re-procesa las que ya están
            'sugeridas' (útil cuando se cambian reglas o defaults de subtag).
            NUNCA toca tag_status='aprobado'.

    Devuelve dict con {procesadas, sugeridas, sin_match}.
    """
    tags_by_code = {
        r["code"]: r["id"]
        for r in conn.execute("SELECT code, id FROM tags").fetchall()
    }

    where = ["1=1"]
    params: list = []
    if cuenta_id is not None:
        where.append("cuenta_id = ?")
        params.append(cuenta_id)
    if solo_sin_tag:
        if incluir_sugeridos:
            where.append("(tag_id IS NULL OR tag_status = 'sugerido')")
        else:
            where.append("tag_id IS NULL")

    rows = conn.execute(
        f"""
        SELECT id, concepto, observaciones, importe, tipo
        FROM transactions
        WHERE {' AND '.join(where)}
        """,
        params,
    ).fetchall()

    # Para cada tag por code, también necesitamos su parent_id (si es subtag).
    tags_meta = {
        r["code"]: {"id": r["id"], "parent_id": r["parent_id"]}
        for r in conn.execute("SELECT code, id, parent_id FROM tags").fetchall()
    }

    sugeridas = 0
    sin_match = 0
    for r in rows:
        code = sugerir_tag_code(r["concepto"], r["observaciones"], r["importe"], r["tipo"])
        if not code or code not in tags_meta:
            sin_match += 1
            continue
        meta = tags_meta[code]
        if meta["parent_id"]:
            # Es un subtag: tag_id = parent, subtag_id = este
            conn.execute(
                "UPDATE transactions SET tag_id = ?, subtag_id = ?, "
                "tag_status = 'sugerido' WHERE id = ?",
                (meta["parent_id"], meta["id"], r["id"]),
            )
        else:
            # Es parent. ¿Tiene un subtag por defecto?
            default_sub_code = DEFAULT_SUBTAG_POR_PARENT.get(code)
            default_subtag_id = None
            if default_sub_code and default_sub_code in tags_meta:
                default_subtag_id = tags_meta[default_sub_code]["id"]
            conn.execute(
                "UPDATE transactions SET tag_id = ?, subtag_id = ?, "
                "tag_status = 'sugerido' WHERE id = ?",
                (meta["id"], default_subtag_id, r["id"]),
            )
        sugeridas += 1

    # ----- Pasada extra: rellenar subtag por defecto en transacciones que
    # ya tienen tag (puesto por el learner o pasadas anteriores) pero les
    # falta subtag. Solo afecta a status NULL o 'sugerido'. -----
    rellenadas = aplicar_subtags_default(conn, cuenta_id=cuenta_id)

    conn.commit()
    return {
        "procesadas": len(rows),
        "sugeridas": sugeridas,
        "sin_match": sin_match,
        "subtags_rellenados": rellenadas,
    }


def aplicar_subtags_default(
    conn: sqlite3.Connection,
    cuenta_id: int | None = None,
) -> int:
    """Para transacciones con tag_id pero sin subtag_id (y no aprobadas),
    asigna el subtag por defecto del parent si DEFAULT_SUBTAG_POR_PARENT
    lo define. Devuelve el número de filas actualizadas."""
    # Map tag_id (parent) -> default subtag_id
    code_to_id = {
        r["code"]: r["id"]
        for r in conn.execute("SELECT code, id FROM tags").fetchall()
    }
    parent_to_default_subtag: dict[int, int] = {}
    for parent_code, sub_code in DEFAULT_SUBTAG_POR_PARENT.items():
        parent_id = code_to_id.get(parent_code)
        subtag_id = code_to_id.get(sub_code)
        if parent_id and subtag_id:
            parent_to_default_subtag[parent_id] = subtag_id

    where = [
        "tag_id IS NOT NULL",
        "subtag_id IS NULL",
        "(tag_status IS NULL OR tag_status = 'sugerido')",
    ]
    params: list = []
    if cuenta_id is not None:
        where.append("cuenta_id = ?")
        params.append(cuenta_id)

    rows = conn.execute(
        f"SELECT id, tag_id FROM transactions WHERE {' AND '.join(where)}",
        params,
    ).fetchall()

    n = 0
    for r in rows:
        target = parent_to_default_subtag.get(r["tag_id"])
        if target is None:
            continue
        conn.execute(
            "UPDATE transactions SET subtag_id = ?, tag_status = 'sugerido' "
            "WHERE id = ?",
            (target, r["id"]),
        )
        n += 1
    conn.commit()
    return n
