import hashlib
import os
import secrets
from datetime import date, datetime, time, timedelta
import psycopg2
from werkzeug.security import check_password_hash, generate_password_hash

MODOS_EXCEDENTE = ("normal", "aviso_enviado", "paquete_activo", "pausado_por_tope")
MAX_INTENTOS_CLAVE = 3
BLOQUEO_MINUTOS = 60
MAX_SESIONES_CONCURRENTES = 2

PLANES_SMS_COLOMBIA = {
    "base_2000": {"tope": 2000, "umbral": 1800, "paquete_extra_default": 1000},
    "alto_4000": {"tope": 4000, "umbral": 3600, "paquete_extra_default": 2000},
    "alto_10000": {"tope": 10000, "umbral": 9000, "paquete_extra_default": 5000},
    "enterprise_20000": {"tope": 20000, "umbral": 18000, "paquete_extra_default": 10000},
    "mega_50000": {"tope": 50000, "umbral": 45000, "paquete_extra_default": 20000},
}

CATALOGO_SERVICIOS_POR_NICHO = {
    "lavadero": [
        ("Lavado Sencillo (Automóvil)", 35, 25000),
        ("Lavado General + Aspirado", 60, 45000),
        ("Lavado SUV / Camioneta", 75, 55000),
        ("Lavado Moto", 25, 18000),
        ("Polichado / Detailing", 180, 190000),
    ],
    "odontologia": [
        ("Valoración Inicial (Primera vez)", 30, 60000),
        ("Limpieza / Profilaxis Dental", 45, 95000),
        ("Control de Ortodoncia", 25, 70000),
        ("Aclaramiento / Diseño de Sonrisa", 60, 350000),
    ],
    "educacion": [
        ("Cita de Admisiones", 30, 0),
        ("Secretaría / Matrículas", 20, 0),
        ("Orientación Académica o Vocacional", 40, 0),
        ("Radicación PQRS / Trámite", 15, 0),
    ],
    "juridico": [
        ("Consulta Inicial / Diagnóstico", 45, 120000),
        ("Revisión de Contrato / Documento", 60, 180000),
        ("Seguimiento de Proceso", 30, 0),
    ],
    "canino": [
        ("Baño Sanitario / Mascota Pequeña", 45, 40000),
        ("Baño y Peluquería Completa", 90, 65000),
        ("Corte de Uñas y Limpieza de Oídos", 20, 22000),
    ],
    "salon": [
        ("Corte Cabello", 30, 28000),
        ("Cepillado / Peinado", 45, 38000),
        ("Coloración / Retoque", 120, 140000),
    ],
    "conjunto": [
        ("Autorización de Trasteo / Mudanza", 180, 0),
        ("Uso Ascensor de Carga (Trasteo)", 120, 0),
        ("Reserva Salón Social / Comunal", 240, 0),
        ("Reserva Zona BBQ / Kiosko", 180, 0),
    ],
    "general": [
        ("Atención / Consulta General", 30, 0),
        ("Seguimiento / Trámite", 20, 0),
    ],
}

VENTANAS_DEFECTO_POR_NICHO = {
    "conjunto": {
        "Autorización de Trasteo / Mudanza": ("08:00", "17:00", "0,1,2,3,4,5", True),
        "Uso Ascensor de Carga (Trasteo)": ("08:00", "17:00", "0,1,2,3,4,5", True),
        "Reserva Salón Social / Comunal": ("09:00", "23:00", "0,1,2,3,4,5,6", False),
        "Reserva Zona BBQ / Kiosko": ("10:00", "22:00", "4,5,6", False),
    }
}


def _get_conn():
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL no configurada")
    return psycopg2.connect(url)


def _periodo_actual(tz_offset_horas: int = -5) -> str:
    ahora = datetime.utcnow() + timedelta(hours=tz_offset_horas)
    return ahora.strftime("%Y-%m")


def _hash_token_sesion(token_plano: str) -> str:
    return hashlib.sha256((token_plano or "").encode("utf-8")).hexdigest()


def _parsear_dias_csv(csv_dias: str | None) -> set[int]:
    dias = set()
    for parte in (csv_dias or "").split(","):
        p = parte.strip()
        if p.isdigit():
            val = int(p)
            if 0 <= val <= 6:
                dias.add(val)
    return dias


def _parsear_hhmm(valor: str | None) -> time | None:
    if not valor:
        return None
    partes = str(valor).strip().split(":")
    if len(partes) != 2 or not (partes[0].isdigit() and partes[1].isdigit()):
        return None
    h, m = int(partes[0]), int(partes[1])
    if 0 <= h <= 23 and 0 <= m <= 59:
        return time(h, m)
    return None


def clasificar_plan_sms(tope: int) -> str:
    if tope >= 50000:
        return "mega_50000"
    if tope >= 20000:
        return "enterprise_20000"
    if tope >= 10000:
        return "alto_10000"
    if tope >= 4000:
        return "alto_4000"
    if tope == 2000:
        return "base_2000"
    return "custom"


def detectar_nicho_extendido(nombre: str = "", tipo_nicho: str = "") -> str:
    texto = f"{nombre or ''} {tipo_nicho or ''}".lower()
    if any(k in texto for k in ("conjunto", "propiedad horizontal", "copropiedad", "ph ", "trasteo", "mudanza", "ascensor", "salon comunal", "salón comunal", "salon social", "salón social")):
        return "conjunto"
    if any(k in texto for k in ("lavadero", "carwash", "car wash", "autolavado", "bahia", "bahía", "detailing")):
        return "lavadero"
    if any(k in texto for k in ("odont", "dental", "ortodoncia", "endodoncia", "clinica dental", "clínica dental")):
        return "odontologia"
    if any(k in texto for k in ("colegio", "universidad", "educac", "instituto", "academia", "matricula", "matrícula")):
        return "educacion"
    if any(k in texto for k in ("abogad", "bufete", "juridic", "jurídic", "legal", "notar", "litigio")):
        return "juridico"
    if any(k in texto for k in ("canin", "mascota", "veterinar", "groomer", "pet")):
        return "canino"
    if any(k in texto for k in ("salon", "salón", "peluquer", "barber", "estetic")):
        return "salon"
    limpio = (tipo_nicho or "general").strip().lower()
    return limpio if limpio in CATALOGO_SERVICIOS_POR_NICHO else "general"


def inicializar_extension_segura():
    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'estados' AND column_name = 'numero'
                """)
                if cur.fetchone():
                    cur.execute("SAVEPOINT sp_ext_estados_numero;")
                    try:
                        cur.execute("ALTER TABLE estados ALTER COLUMN numero DROP NOT NULL;")
                        cur.execute("RELEASE SAVEPOINT sp_ext_estados_numero;")
                    except Exception:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_ext_estados_numero;")

                for ddl in [
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS nicho VARCHAR(30) NOT NULL DEFAULT 'general';",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS plan_sms VARCHAR(30) NOT NULL DEFAULT 'base_2000';",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS tope_mensual_sms INTEGER NOT NULL DEFAULT 2000;",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS umbral_alerta_sms INTEGER NOT NULL DEFAULT 1800;",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS paquete_extra_sms INTEGER NOT NULL DEFAULT 0;",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS estado_excedente VARCHAR(30) NOT NULL DEFAULT 'normal';",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS tiene_multiples_profesionales BOOLEAN NOT NULL DEFAULT FALSE;",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS modo_asignacion VARCHAR(30) NOT NULL DEFAULT 'seleccion_cliente';",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS intentos_fallidos_clave INTEGER NOT NULL DEFAULT 0;",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS bloqueado_hasta TIMESTAMP NULL;",
                    "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS bloqueado_por_admin BOOLEAN NOT NULL DEFAULT FALSE;",
                ]:
                    cur.execute(ddl)

                for ddl in [
                    "ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS dias_descanso_semana VARCHAR(32) NOT NULL DEFAULT '';",
                    "ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS horario_inicio_jornada VARCHAR(5) NOT NULL DEFAULT '08:00';",
                    "ALTER TABLE profesionales ADD COLUMN IF NOT EXISTS horario_fin_jornada VARCHAR(5) NOT NULL DEFAULT '19:00';",
                ]:
                    cur.execute(ddl)

                for ddl in [
                    "ALTER TABLE servicios ADD COLUMN IF NOT EXISTS hora_permitida_inicio VARCHAR(5) NULL;",
                    "ALTER TABLE servicios ADD COLUMN IF NOT EXISTS hora_permitida_fin VARCHAR(5) NULL;",
                    "ALTER TABLE servicios ADD COLUMN IF NOT EXISTS dias_permitidos_semana VARCHAR(32) NOT NULL DEFAULT '0,1,2,3,4,5,6';",
                    "ALTER TABLE servicios ADD COLUMN IF NOT EXISTS requiere_ascensor_carga BOOLEAN NOT NULL DEFAULT FALSE;",
                ]:
                    cur.execute(ddl)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS descansos_profesional (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL,
                        profesional_id INTEGER NOT NULL,
                        fecha_descanso DATE NOT NULL,
                        motivo VARCHAR(120) NOT NULL DEFAULT 'descanso',
                        creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (tenant_id, profesional_id, fecha_descanso)
                    );
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_descansos_prof_fecha
                    ON descansos_profesional (tenant_id, profesional_id, fecha_descanso);
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS uso_mensajes_whatsapp (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL,
                        periodo_mes VARCHAR(7) NOT NULL,
                        entrantes INTEGER NOT NULL DEFAULT 0,
                        salientes INTEGER NOT NULL DEFAULT 0,
                        total_mensajes INTEGER NOT NULL DEFAULT 0,
                        actualizado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (tenant_id, periodo_mes)
                    );
                """)
                for ddl in [
                    "ALTER TABLE uso_mensajes_whatsapp ADD COLUMN IF NOT EXISTS mensajes_extra_consumidos INTEGER NOT NULL DEFAULT 0;",
                    "ALTER TABLE uso_mensajes_whatsapp ADD COLUMN IF NOT EXISTS aviso_100_enviado BOOLEAN NOT NULL DEFAULT FALSE;",
                ]:
                    cur.execute(ddl)

                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_uso_mensajes_tenant_periodo
                    ON uso_mensajes_whatsapp (tenant_id, periodo_mes DESC);
                """)

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS sesiones_tenant_activas (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL,
                        rol VARCHAR(20) NOT NULL CHECK (rol IN ('cliente', 'admin')),
                        token_hash VARCHAR(128) NOT NULL UNIQUE,
                        ultimo_uso TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        expira_en TIMESTAMP NOT NULL
                    );
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_sesiones_tenant_activas_lookup
                    ON sesiones_tenant_activas (tenant_id, expira_en);
                """)

                for ddl in [
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS placa_vehiculo VARCHAR(20);",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS tipo_vehiculo VARCHAR(40);",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS motivo_consulta TEXT;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS origen VARCHAR(20) NOT NULL DEFAULT 'bot';",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS es_sin_cita BOOLEAN NOT NULL DEFAULT FALSE;",
                    "ALTER TABLE citas ADD COLUMN IF NOT EXISTS atendido_en TIMESTAMP NULL;",
                ]:
                    cur.execute(ddl)

                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_citas_tenant_prof_rango
                    ON citas (tenant_id, profesional_id, hora_inicio, hora_fin)
                    WHERE estado IS DISTINCT FROM 'cancelada';
                """)
    finally:
        conn.close()


def configurar_ventana_servicio(
    tenant_id: int,
    servicio_nombre: str,
    hora_inicio: str | None,
    hora_fin: str | None,
    dias_permitidos: list[int] | str = "0,1,2,3,4,5,6",
    requiere_ascensor_carga: bool = False,
) -> dict:
    if isinstance(dias_permitidos, list):
        dias_limpios = sorted({int(d) for d in dias_permitidos if 0 <= int(d) <= 6})
    else:
        dias_limpios = sorted(_parsear_dias_csv(dias_permitidos))
    csv_dias = ",".join(str(d) for d in dias_limpios) or "0,1,2,3,4,5,6"

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE servicios
                    SET hora_permitida_inicio = %s,
                        hora_permitida_fin = %s,
                        dias_permitidos_semana = %s,
                        requiere_ascensor_carga = %s
                    WHERE tenant_id = %s AND lower(nombre) = lower(%s)
                    RETURNING id;
                    """,
                    (
                        (hora_inicio or "")[:5] or None,
                        (hora_fin or "")[:5] or None,
                        csv_dias,
                        bool(requiere_ascensor_carga),
                        int(tenant_id),
                        (servicio_nombre or "").strip(),
                    ),
                )
                row = cur.fetchone()
                if not row:
                    return {"ok": False, "error": "servicio_no_encontrado"}
                return {"ok": True, "servicio_id": int(row[0]), "dias_permitidos": csv_dias}
    finally:
        conn.close()


def _validar_ventana_servicio(cur, tenant_id: int, servicio_nombre: str, hora_inicio: datetime, hora_fin: datetime) -> str | None:
    cur.execute(
        """
        SELECT hora_permitida_inicio, hora_permitida_fin, COALESCE(dias_permitidos_semana, '0,1,2,3,4,5,6')
        FROM servicios
        WHERE tenant_id = %s AND lower(nombre) = lower(%s)
        LIMIT 1;
        """,
        (int(tenant_id), (servicio_nombre or "").strip()),
    )
    row = cur.fetchone()
    if not row:
        return None

    ini_str, fin_str, dias_csv = row
    dias_validos = _parsear_dias_csv(dias_csv)
    if dias_validos and hora_inicio.weekday() not in dias_validos:
        return "dia_no_permitido"

    t_ini = _parsear_hhmm(ini_str)
    t_fin = _parsear_hhmm(fin_str)
    if t_ini and t_fin:
        if hora_inicio.time() < t_ini or hora_fin.time() > t_fin:
            return "fuera_de_horario_permitido"
    return None


def configurar_descanso_semanal_profesional(
    tenant_id: int,
    profesional_id: int,
    dias_semana: list[int] | str,
    horario_inicio: str = "08:00",
    horario_fin: str = "19:00",
) -> dict:
    if isinstance(dias_semana, list):
        dias_limpios = sorted({int(d) for d in dias_semana if 0 <= int(d) <= 6})
    else:
        dias_limpios = sorted(_parsear_dias_csv(dias_semana))
    csv_val = ",".join(str(d) for d in dias_limpios)

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE profesionales
                    SET dias_descanso_semana = %s,
                        horario_inicio_jornada = %s,
                        horario_fin_jornada = %s
                    WHERE id = %s AND tenant_id = %s
                    RETURNING id, dias_descanso_semana;
                    """,
                    (csv_val, (horario_inicio or "08:00")[:5], (horario_fin or "19:00")[:5], int(profesional_id), int(tenant_id)),
                )
                row = cur.fetchone()
                if not row:
                    return {"ok": False, "error": "profesional_no_encontrado"}
                return {"ok": True, "profesional_id": row[0], "dias_descanso_semana": row[1]}
    finally:
        conn.close()


def registrar_descanso_puntual_profesional(
    tenant_id: int,
    profesional_id: int,
    fecha_descanso: date,
    motivo: str = "descanso",
) -> dict:
    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO descansos_profesional (tenant_id, profesional_id, fecha_descanso, motivo)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (tenant_id, profesional_id, fecha_descanso)
                    DO UPDATE SET motivo = EXCLUDED.motivo
                    RETURNING id;
                    """,
                    (int(tenant_id), int(profesional_id), fecha_descanso, (motivo or "descanso")[:120]),
                )
                row = cur.fetchone()
                return {"ok": True, "id": row[0], "fecha_descanso": fecha_descanso.isoformat()}
    finally:
        conn.close()


def profesional_esta_en_descanso(cur, tenant_id: int, profesional_id: int | None, fecha_hora: datetime) -> bool:
    if not profesional_id:
        return False
    cur.execute(
        """
        SELECT COALESCE(dias_descanso_semana, '')
        FROM profesionales
        WHERE id = %s AND tenant_id = %s;
        """,
        (int(profesional_id), int(tenant_id)),
    )
    row = cur.fetchone()
    if row and fecha_hora.weekday() in _parsear_dias_csv(row[0]):
        return True

    cur.execute(
        """
        SELECT 1
        FROM descansos_profesional
        WHERE tenant_id = %s AND profesional_id = %s AND fecha_descanso = %s
        LIMIT 1;
        """,
        (int(tenant_id), int(profesional_id), fecha_hora.date()),
    )
    return cur.fetchone() is not None


def obtener_profesionales_disponibles_en_fecha(tenant_id: int, fecha_objetivo: date) -> list[dict]:
    dia_sem = fecha_objetivo.weekday()
    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.id, p.nombre, COALESCE(p.dias_descanso_semana, '')
                FROM profesionales p
                WHERE p.tenant_id = %s
                  AND COALESCE(p.activo, TRUE) = TRUE
                  AND NOT EXISTS (
                      SELECT 1 FROM descansos_profesional d
                      WHERE d.tenant_id = p.tenant_id
                        AND d.profesional_id = p.id
                        AND d.fecha_descanso = %s
                  )
                ORDER BY p.id ASC;
                """,
                (int(tenant_id), fecha_objetivo),
            )
            libres = []
            for pid, nombre, csv_dias in cur.fetchall():
                if dia_sem not in _parsear_dias_csv(csv_dias):
                    libres.append({"id": int(pid), "nombre": nombre})
            return libres
    finally:
        conn.close()


def sembrar_servicios_por_nicho(tenant_id: int, nombre_negocio: str = "", tipo_nicho: str = "") -> dict:
    nicho = detectar_nicho_extendido(nombre_negocio, tipo_nicho)
    items = CATALOGO_SERVICIOS_POR_NICHO.get(nicho, CATALOGO_SERVICIOS_POR_NICHO["general"])
    ventanas = VENTANAS_DEFECTO_POR_NICHO.get(nicho, {})

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE tenants SET nicho = %s WHERE id = %s;", (nicho, int(tenant_id)))
                cur.execute("SELECT COUNT(*) FROM servicios WHERE tenant_id = %s;", (int(tenant_id),))
                existentes = int(cur.fetchone()[0] or 0)
                if existentes > 0:
                    return {"ok": True, "nicho": nicho, "insertados": 0, "motivo": "ya_tiene_servicios"}

                for nombre_srv, dur_min, precio in items:
                    h_ini, h_fin, d_csv, req_asc = ventanas.get(
                        nombre_srv, (None, None, "0,1,2,3,4,5,6", False)
                    )
                    cur.execute(
                        """
                        INSERT INTO servicios (
                            tenant_id, nombre, duracion_min, precio, activo,
                            hora_permitida_inicio, hora_permitida_fin,
                            dias_permitidos_semana, requiere_ascensor_carga
                        )
                        VALUES (%s, %s, %s, %s, TRUE, %s, %s, %s, %s);
                        """,
                        (int(tenant_id), nombre_srv, int(dur_min), float(precio), h_ini, h_fin, d_csv, req_asc),
                    )
                return {"ok": True, "nicho": nicho, "insertados": len(items)}
    finally:
        conn.close()


def configurar_plan_sms_tenant(tenant_id: int, plan_o_tope: int | str) -> dict:
    if isinstance(plan_o_tope, str) and plan_o_tope in PLANES_SMS_COLOMBIA:
        cfg = PLANES_SMS_COLOMBIA[plan_o_tope]
        tope, umbral, plan_codigo = cfg["tope"], cfg["umbral"], plan_o_tope
    else:
        tope = max(100, int(plan_o_tope))
        umbral = int(tope * 0.9)
        plan_codigo = clasificar_plan_sms(tope)

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE tenants
                    SET plan_sms = %s,
                        tope_mensual_sms = %s,
                        umbral_alerta_sms = %s
                    WHERE id = %s
                    RETURNING id, plan_sms, tope_mensual_sms, umbral_alerta_sms;
                    """,
                    (plan_codigo, tope, umbral, int(tenant_id)),
                )
                row = cur.fetchone()
                if not row:
                    return {"ok": False, "error": "tenant_no_encontrado"}
                return {
                    "ok": True,
                    "tenant_id": row[0],
                    "plan_sms": row[1],
                    "tope_mensual_sms": row[2],
                    "umbral_alerta_sms": row[3],
                }
    finally:
        conn.close()


def obtener_resumen_consumo_tenant(tenant_id: int, periodo_mes: str | None = None) -> dict:
    periodo = periodo_mes or _periodo_actual()
    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COALESCE(t.plan_sms, 'base_2000'),
                    COALESCE(t.tope_mensual_sms, 2000),
                    COALESCE(t.umbral_alerta_sms, 1800),
                    COALESCE(t.paquete_extra_sms, 0),
                    COALESCE(t.estado_excedente, 'normal'),
                    COALESCE(u.entrantes, 0),
                    COALESCE(u.salientes, 0),
                    COALESCE(u.total_mensajes, 0),
                    COALESCE(u.mensajes_extra_consumidos, 0),
                    COALESCE(u.aviso_100_enviado, FALSE)
                FROM tenants t
                LEFT JOIN uso_mensajes_whatsapp u
                  ON u.tenant_id = t.id AND u.periodo_mes = %s
                WHERE t.id = %s;
                """,
                (periodo, int(tenant_id)),
            )
            row = cur.fetchone()
            if not row:
                return {"ok": False, "error": "tenant_no_encontrado"}

            plan_sms, tope_base, umbral, extra_pkg, estado_exc, ent, sal, total, extra_cons, aviso_100 = row
            cupo_efectivo = int(tope_base) + max(0, int(extra_pkg))
            pct = round((int(total) / cupo_efectivo) * 100, 1) if cupo_efectivo > 0 else 0.0
            return {
                "ok": True,
                "periodo_mes": periodo,
                "plan_sms": plan_sms,
                "tope_base": int(tope_base),
                "umbral_alerta": int(umbral),
                "paquete_extra_sms": int(extra_pkg),
                "cupo_efectivo": cupo_efectivo,
                "entrantes": int(ent),
                "salientes": int(sal),
                "total_mensajes": int(total),
                "mensajes_extra_consumidos": int(extra_cons),
                "porcentaje_uso": pct,
                "estado_excedente": estado_exc,
                "aviso_100_enviado": bool(aviso_100),
            }
    finally:
        conn.close()


def registrar_consumo_y_evaluar_tope(
    tenant_id: int,
    entrantes: int = 0,
    salientes: int = 0,
    periodo_mes: str | None = None,
) -> dict:
    periodo = periodo_mes or _periodo_actual()
    inc_in = max(0, int(entrantes or 0))
    inc_out = max(0, int(salientes or 0))
    inc_total = inc_in + inc_out

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        COALESCE(tope_mensual_sms, 2000),
                        COALESCE(umbral_alerta_sms, 1800),
                        COALESCE(paquete_extra_sms, 0),
                        COALESCE(estado_excedente, 'normal')
                    FROM tenants
                    WHERE id = %s
                    FOR UPDATE;
                    """,
                    (int(tenant_id),),
                )
                row_t = cur.fetchone()
                if not row_t:
                    return {"ok": False, "error": "tenant_no_encontrado"}

                tope_base, umbral, paquete_extra, estado_exc = (
                    int(row_t[0]),
                    int(row_t[1]),
                    int(row_t[2]),
                    str(row_t[3] or "normal"),
                )
                cupo_efectivo = tope_base + max(0, paquete_extra)

                cur.execute(
                    """
                    INSERT INTO uso_mensajes_whatsapp (
                        tenant_id, periodo_mes, entrantes, salientes, total_mensajes,
                        mensajes_extra_consumidos, aviso_100_enviado, actualizado_en
                    )
                    VALUES (%s, %s, 0, 0, 0, 0, FALSE, CURRENT_TIMESTAMP)
                    ON CONFLICT (tenant_id, periodo_mes) DO NOTHING;
                    """,
                    (int(tenant_id), periodo),
                )
                cur.execute(
                    """
                    SELECT total_mensajes, mensajes_extra_consumidos, aviso_100_enviado
                    FROM uso_mensajes_whatsapp
                    WHERE tenant_id = %s AND periodo_mes = %s
                    FOR UPDATE;
                    """,
                    (int(tenant_id), periodo),
                )
                total_prev, extra_prev, aviso_enviado = cur.fetchone()
                total_prev = int(total_prev or 0)
                extra_prev = int(extra_prev or 0)
                aviso_enviado = bool(aviso_enviado)

                nuevo_total = total_prev + inc_total
                exceso_nuevo = max(0, nuevo_total - cupo_efectivo)
                exceso_prev = max(0, total_prev - cupo_efectivo)
                inc_extra = max(0, exceso_nuevo - exceso_prev)

                cur.execute(
                    """
                    UPDATE uso_mensajes_whatsapp
                    SET entrantes = entrantes + %s,
                        salientes = salientes + %s,
                        total_mensajes = %s,
                        mensajes_extra_consumidos = %s,
                        actualizado_en = CURRENT_TIMESTAMP
                    WHERE tenant_id = %s AND periodo_mes = %s;
                    """,
                    (inc_in, inc_out, nuevo_total, extra_prev + inc_extra, int(tenant_id), periodo),
                )

                disparar_aviso_100 = False
                if nuevo_total >= tope_base and not aviso_enviado:
                    disparar_aviso_100 = True
                    cur.execute(
                        """
                        UPDATE uso_mensajes_whatsapp
                        SET aviso_100_enviado = TRUE
                        WHERE tenant_id = %s AND periodo_mes = %s;
                        """,
                        (int(tenant_id), periodo),
                    )
                    if estado_exc == "normal":
                        estado_exc = "aviso_enviado"
                        cur.execute(
                            "UPDATE tenants SET estado_excedente = %s WHERE id = %s;",
                            (estado_exc, int(tenant_id)),
                        )

                return {
                    "ok": True,
                    "periodo_mes": periodo,
                    "total_mensajes": nuevo_total,
                    "tope_base": tope_base,
                    "umbral_alerta": umbral,
                    "paquete_extra_sms": paquete_extra,
                    "cupo_efectivo": cupo_efectivo,
                    "mensajes_extra_consumidos": extra_prev + inc_extra,
                    "estado_excedente": estado_exc,
                    "disparar_aviso_100": disparar_aviso_100,
                }
    finally:
        conn.close()


def responder_oferta_paquete_sms(tenant_id: int, acepta: bool, mensajes_paquete: int | None = None) -> dict:
    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                if acepta:
                    if mensajes_paquete is None:
                        cur.execute("SELECT COALESCE(plan_sms, 'base_2000') FROM tenants WHERE id = %s;", (int(tenant_id),))
                        plan_row = cur.fetchone()
                        plan_key = plan_row[0] if plan_row else "base_2000"
                        extra = PLANES_SMS_COLOMBIA.get(plan_key, PLANES_SMS_COLOMBIA["base_2000"])["paquete_extra_default"]
                    else:
                        extra = max(1, int(mensajes_paquete))

                    cur.execute(
                        """
                        UPDATE tenants
                        SET paquete_extra_sms = COALESCE(paquete_extra_sms, 0) + %s,
                            estado_excedente = 'paquete_activo'
                        WHERE id = %s
                        RETURNING tope_mensual_sms, paquete_extra_sms, estado_excedente;
                        """,
                        (extra, int(tenant_id)),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE tenants
                        SET estado_excedente = 'pausado_por_tope'
                        WHERE id = %s
                        RETURNING tope_mensual_sms, paquete_extra_sms, estado_excedente;
                        """,
                        (int(tenant_id),),
                    )
                row = cur.fetchone()
                if not row:
                    return {"ok": False, "error": "tenant_no_encontrado"}
                return {
                    "ok": True,
                    "tope_mensual_sms": int(row[0]),
                    "paquete_extra_sms": int(row[1]),
                    "estado_excedente": str(row[2]),
                }
    finally:
        conn.close()


def construir_aviso_100_sms(nombre_negocio: str, estado_consumo: dict) -> str:
    return (
        f"⚠️ *Consumo al 100% ({estado_consumo['periodo_mes']}) - {nombre_negocio}*\n"
        f"Alcanzaste tu cupo base de *{estado_consumo['tope_base']} mensajes*.\n\n"
        "¿Deseas activar un *paquete adicional* para seguir enviando recordatorios y campañas este mes?\n"
        "• Responde *ACEPTAR PAQUETE* para sumar cupo extra.\n"
        "• Responde *SOLO MENSUALIDAD* para mantener tu plan normal y pausar envíos automáticos hasta el próximo ciclo."
    )


def construir_aviso_vehiculo_listo(nombre_negocio: str, cliente_nombre: str, placa: str | None = None) -> str:
    ref_placa = f" (placa *{placa.strip().upper()}*)" if placa else ""
    return (
        f"🚗 *{nombre_negocio}*\n"
        f"Hola {cliente_nombre}, tu vehículo{ref_placa} ya está *listo para recoger*."
    )


def puede_enviar_mensaje_automatico(tenant_id: int, es_critico_o_respuesta_directa: bool = False) -> bool:
    if es_critico_o_respuesta_directa:
        return True
    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COALESCE(tope_mensual_sms, 2000),
                    COALESCE(paquete_extra_sms, 0),
                    COALESCE(estado_excedente, 'normal')
                FROM tenants
                WHERE id = %s;
                """,
                (int(tenant_id),),
            )
            row = cur.fetchone()
            if not row:
                return True
            tope_base, paquete_extra, estado_exc = int(row[0]), int(row[1]), str(row[2] or "normal")
            cupo_efectivo = tope_base + max(0, paquete_extra)
            if estado_exc == "pausado_por_tope":
                return False

            periodo = _periodo_actual()
            cur.execute(
                """
                SELECT COALESCE(total_mensajes, 0)
                FROM uso_mensajes_whatsapp
                WHERE tenant_id = %s AND periodo_mes = %s;
                """,
                (int(tenant_id), periodo),
            )
            row_u = cur.fetchone()
            total = int(row_u[0] or 0) if row_u else 0
            return total < cupo_efectivo
    finally:
        conn.close()


def obtener_contexto_equipo_tenant(cur, tenant_id: int) -> dict:
    cur.execute(
        """
        SELECT
            COALESCE(tiene_multiples_profesionales, FALSE),
            COALESCE(modo_asignacion, 'seleccion_cliente')
        FROM tenants
        WHERE id = %s;
        """,
        (int(tenant_id),),
    )
    row = cur.fetchone()
    tiene_multiples = bool(row[0]) if row else False
    modo = str(row[1] or "ninguno") if row else "ninguno"

    cur.execute(
        """
        SELECT id, nombre
        FROM profesionales
        WHERE tenant_id = %s AND COALESCE(activo, TRUE) = TRUE
        ORDER BY id ASC;
        """,
        (int(tenant_id),),
    )
    activos = cur.fetchall()
    es_multi_efectivo = tiene_multiples and len(activos) > 1
    profesional_unico_id = activos[0][0] if activos else None
    profesional_unico_nombre = activos[0][1] if activos else "Atención Principal"

    return {
        "tiene_multiples_configurado": tiene_multiples,
        "es_multi_efectivo": es_multi_efectivo,
        "modo_asignacion": modo if es_multi_efectivo else "unipersonal",
        "total_activos": len(activos),
        "profesionales_activos": [{"id": r[0], "nombre": r[1]} for r in activos],
        "profesional_unico_id": profesional_unico_id,
        "profesional_unico_nombre": profesional_unico_nombre,
    }


def agendar_cita_respetando_aislamiento(
    tenant_id: int,
    profesional_id: int | None,
    cliente_telefono: str,
    cliente_nombre: str,
    servicio_nombre: str,
    hora_inicio: datetime,
    duracion_min: int = 30,
    monto: float = 0.0,
    placa_vehiculo: str | None = None,
    tipo_vehiculo: str | None = None,
    motivo_consulta: str | None = None,
) -> dict:
    dur = max(5, int(duracion_min or 30))
    hora_fin = hora_inicio + timedelta(minutes=dur)

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                motivo_ventana = _validar_ventana_servicio(cur, int(tenant_id), servicio_nombre, hora_inicio, hora_fin)
                if motivo_ventana:
                    return {"ok": False, "motivo": motivo_ventana}

                ctx = obtener_contexto_equipo_tenant(cur, int(tenant_id))

                if ctx["es_multi_efectivo"]:
                    if not profesional_id:
                        return {"ok": False, "motivo": "profesional_requerido"}
                    cur.execute(
                        """
                        SELECT id, nombre, COALESCE(activo, TRUE)
                        FROM profesionales
                        WHERE id = %s AND tenant_id = %s
                        FOR UPDATE;
                        """,
                        (int(profesional_id), int(tenant_id)),
                    )
                    prof = cur.fetchone()
                    if not prof or not prof[2]:
                        return {"ok": False, "motivo": "profesional_no_disponible"}

                    prof_id_final = int(prof[0])
                    prof_nombre_final = prof[1]

                    if profesional_esta_en_descanso(cur, int(tenant_id), prof_id_final, hora_inicio):
                        return {"ok": False, "motivo": "profesional_en_descanso"}

                    cur.execute(
                        """
                        SELECT id
                        FROM citas
                        WHERE tenant_id = %s
                          AND profesional_id = %s
                          AND estado IS DISTINCT FROM 'cancelada'
                          AND hora_inicio IS NOT NULL
                          AND hora_fin IS NOT NULL
                          AND hora_inicio < %s
                          AND hora_fin > %s
                        LIMIT 1;
                        """,
                        (int(tenant_id), prof_id_final, hora_fin, hora_inicio),
                    )
                else:
                    cur.execute("SELECT id FROM tenants WHERE id = %s FOR UPDATE;", (int(tenant_id),))
                    prof_id_final = ctx["profesional_unico_id"]
                    prof_nombre_final = ctx["profesional_unico_nombre"]

                    if profesional_esta_en_descanso(cur, int(tenant_id), prof_id_final, hora_inicio):
                        return {"ok": False, "motivo": "profesional_en_descanso"}

                    cur.execute(
                        """
                        SELECT id
                        FROM citas
                        WHERE tenant_id = %s
                          AND estado IS DISTINCT FROM 'cancelada'
                          AND hora_inicio IS NOT NULL
                          AND hora_fin IS NOT NULL
                          AND hora_inicio < %s
                          AND hora_fin > %s
                        LIMIT 1;
                        """,
                        (int(tenant_id), hora_fin, hora_inicio),
                    )

                if cur.fetchone():
                    return {"ok": False, "motivo": "choque_horario"}

                cur.execute(
                    """
                    SELECT COALESCE(MAX(numero_turno), 0) + 1
                    FROM citas
                    WHERE tenant_id = %s;
                    """,
                    (int(tenant_id),),
                )
                turno = int(cur.fetchone()[0] or 1)

                cur.execute(
                    """
                    INSERT INTO citas (
                        tenant_id, cliente_telefono, cliente_nombre, servicio_nombre,
                        fecha, hora_inicio, duracion_total_min, hora_fin,
                        profesional_id, numero_turno, estado, monto,
                        placa_vehiculo, tipo_vehiculo, motivo_consulta,
                        origen, es_sin_cita
                    )
                    VALUES (
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, 'pendiente', %s,
                        %s, %s, %s,
                        'bot', FALSE
                    )
                    RETURNING id, numero_turno;
                    """,
                    (
                        int(tenant_id),
                        cliente_telefono,
                        cliente_nombre,
                        servicio_nombre,
                        hora_inicio.strftime("%Y-%m-%d %H:%M"),
                        hora_inicio,
                        dur,
                        hora_fin,
                        prof_id_final,
                        turno,
                        float(monto or 0),
                        (placa_vehiculo or "").strip().upper() or None,
                        (tipo_vehiculo or "").strip() or None,
                        (motivo_consulta or "").strip() or None,
                    ),
                )
                cita_id, num_turno = cur.fetchone()
                return {
                    "ok": True,
                    "cita_id": int(cita_id),
                    "numero_turno": int(num_turno),
                    "modo_agenda": ctx["modo_asignacion"],
                    "profesional_id": prof_id_final,
                    "profesional_nombre": prof_nombre_final,
                    "hora_inicio": hora_inicio.isoformat(),
                    "hora_fin": hora_fin.isoformat(),
                }
    finally:
        conn.close()


def registrar_atencion_sin_cita(
    tenant_id: int,
    servicio_nombre: str,
    profesional_id: int | None = None,
    cliente_nombre: str = "Cliente sin cita",
    cliente_telefono: str | None = None,
    duracion_min: int = 30,
    monto: float = 0.0,
    estado_inicial: str = "en_atencion",
    hora_inicio: datetime | None = None,
    forzar_sobrecupo: bool = False,
    placa_vehiculo: str | None = None,
    tipo_vehiculo: str | None = None,
    motivo_consulta: str | None = None,
) -> dict:
    estados_permitidos = ("en_espera", "en_atencion", "completada")
    estado_final = estado_inicial if estado_inicial in estados_permitidos else "en_atencion"
    inicio = hora_inicio or (datetime.utcnow() + timedelta(hours=-5))
    dur = max(5, int(duracion_min or 30))
    fin = inicio + timedelta(minutes=dur)

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                if not forzar_sobrecupo:
                    motivo_ventana = _validar_ventana_servicio(cur, int(tenant_id), servicio_nombre, inicio, fin)
                    if motivo_ventana:
                        return {"ok": False, "motivo": motivo_ventana}

                ctx = obtener_contexto_equipo_tenant(cur, int(tenant_id))

                if ctx["es_multi_efectivo"]:
                    if not profesional_id:
                        return {"ok": False, "motivo": "profesional_requerido"}
                    cur.execute(
                        """
                        SELECT id, nombre, COALESCE(activo, TRUE)
                        FROM profesionales
                        WHERE id = %s AND tenant_id = %s
                        FOR UPDATE;
                        """,
                        (int(profesional_id), int(tenant_id)),
                    )
                    prof = cur.fetchone()
                    if not prof or not prof[2]:
                        return {"ok": False, "motivo": "profesional_no_disponible"}

                    prof_id_final = int(prof[0])
                    prof_nombre_final = prof[1]

                    if not forzar_sobrecupo and profesional_esta_en_descanso(cur, int(tenant_id), prof_id_final, inicio):
                        return {"ok": False, "motivo": "profesional_en_descanso"}

                    if not forzar_sobrecupo:
                        cur.execute(
                            """
                            SELECT id
                            FROM citas
                            WHERE tenant_id = %s
                              AND profesional_id = %s
                              AND estado IS DISTINCT FROM 'cancelada'
                              AND hora_inicio IS NOT NULL
                              AND hora_fin IS NOT NULL
                              AND hora_inicio < %s
                              AND hora_fin > %s
                            LIMIT 1;
                            """,
                            (int(tenant_id), prof_id_final, fin, inicio),
                        )
                        if cur.fetchone():
                            return {"ok": False, "motivo": "choque_horario_con_cita_agendada"}
                else:
                    cur.execute("SELECT id FROM tenants WHERE id = %s FOR UPDATE;", (int(tenant_id),))
                    prof_id_final = ctx["profesional_unico_id"]
                    prof_nombre_final = ctx["profesional_unico_nombre"]

                    if not forzar_sobrecupo and profesional_esta_en_descanso(cur, int(tenant_id), prof_id_final, inicio):
                        return {"ok": False, "motivo": "profesional_en_descanso"}

                    if not forzar_sobrecupo:
                        cur.execute(
                            """
                            SELECT id
                            FROM citas
                            WHERE tenant_id = %s
                              AND estado IS DISTINCT FROM 'cancelada'
                              AND hora_inicio IS NOT NULL
                              AND hora_fin IS NOT NULL
                              AND hora_inicio < %s
                              AND hora_fin > %s
                            LIMIT 1;
                            """,
                            (int(tenant_id), fin, inicio),
                        )
                        if cur.fetchone():
                            return {"ok": False, "motivo": "choque_horario_con_cita_agendada"}

                cur.execute(
                    """
                    SELECT COALESCE(MAX(numero_turno), 0) + 1
                    FROM citas
                    WHERE tenant_id = %s;
                    """,
                    (int(tenant_id),),
                )
                turno = int(cur.fetchone()[0] or 1)
                tel_final = (cliente_telefono or "").strip() or f"walkin_{tenant_id}_{turno}"
                atendido_ts = inicio if estado_final in ("en_atencion", "completada") else None

                cur.execute(
                    """
                    INSERT INTO citas (
                        tenant_id, cliente_telefono, cliente_nombre, servicio_nombre,
                        fecha, hora_inicio, duracion_total_min, hora_fin,
                        profesional_id, numero_turno, estado, monto,
                        placa_vehiculo, tipo_vehiculo, motivo_consulta,
                        origen, es_sin_cita, atendido_en
                    )
                    VALUES (
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        'walk_in', TRUE, %s
                    )
                    RETURNING id, numero_turno;
                    """,
                    (
                        int(tenant_id),
                        tel_final,
                        (cliente_nombre or "Cliente sin cita").strip()[:120],
                        servicio_nombre,
                        inicio.strftime("%Y-%m-%d %H:%M"),
                        inicio,
                        dur,
                        fin,
                        prof_id_final,
                        turno,
                        estado_final,
                        float(monto or 0),
                        (placa_vehiculo or "").strip().upper() or None,
                        (tipo_vehiculo or "").strip() or None,
                        (motivo_consulta or "").strip() or None,
                        atendido_ts,
                    ),
                )
                cita_id, num_turno = cur.fetchone()
                return {
                    "ok": True,
                    "cita_id": int(cita_id),
                    "numero_turno": int(num_turno),
                    "origen": "walk_in",
                    "es_sin_cita": True,
                    "estado": estado_final,
                    "profesional_id": prof_id_final,
                    "profesional_nombre": prof_nombre_final,
                    "hora_inicio": inicio.isoformat(),
                    "hora_fin": fin.isoformat(),
                }
    finally:
        conn.close()


def elegir_profesional_disponible_automatico(
    tenant_id: int,
    hora_inicio: datetime,
    duracion_min: int = 30,
) -> dict:
    """
    Para negocios multi-profesional cuando el cliente dice 'cualquiera' o 'el que esté libre'.
    Filtra activos, excluye quienes están en descanso semanal/puntual o con cruce de horario,
    y elige al que tenga MENOS citas activas ese día (balanceo justo de carga).
    """
    dur = max(5, int(duracion_min or 30))
    hora_fin = hora_inicio + timedelta(minutes=dur)
    fecha_dia = hora_inicio.date()
    dia_sem = fecha_dia.weekday()

    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    p.id,
                    p.nombre,
                    COALESCE(p.dias_descanso_semana, ''),
                    (
                        SELECT COUNT(*)
                        FROM citas c
                        WHERE c.tenant_id = p.tenant_id
                          AND c.profesional_id = p.id
                          AND c.estado IS DISTINCT FROM 'cancelada'
                          AND c.hora_inicio IS NOT NULL
                          AND DATE(c.hora_inicio) = %s
                    ) AS citas_hoy
                FROM profesionales p
                WHERE p.tenant_id = %s
                  AND COALESCE(p.activo, TRUE) = TRUE
                  AND NOT EXISTS (
                      SELECT 1 FROM descansos_profesional d
                      WHERE d.tenant_id = p.tenant_id
                        AND d.profesional_id = p.id
                        AND d.fecha_descanso = %s
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM citas c
                      WHERE c.tenant_id = p.tenant_id
                        AND c.profesional_id = p.id
                        AND c.estado IS DISTINCT FROM 'cancelada'
                        AND c.hora_inicio IS NOT NULL
                        AND c.hora_fin IS NOT NULL
                        AND c.hora_inicio < %s
                        AND c.hora_fin > %s
                  )
                ORDER BY citas_hoy ASC, p.id ASC;
                """,
                (fecha_dia, int(tenant_id), fecha_dia, hora_fin, hora_inicio),
            )
            for pid, nombre, csv_dias, citas_hoy in cur.fetchall():
                if dia_sem not in _parsear_dias_csv(csv_dias):
                    return {
                        "ok": True,
                        "profesional_id": int(pid),
                        "profesional_nombre": nombre,
                        "citas_hoy": int(citas_hoy or 0),
                    }
            return {"ok": False, "motivo": "sin_profesionales_libres_en_ese_horario"}
    finally:
        conn.close()


def agendar_cita_auto_o_elegido(
    tenant_id: int,
    profesional_id: int | None,
    cliente_telefono: str,
    cliente_nombre: str,
    servicio_nombre: str,
    hora_inicio: datetime,
    duracion_min: int = 30,
    monto: float = 0.0,
    placa_vehiculo: str | None = None,
    tipo_vehiculo: str | None = None,
    motivo_consulta: str | None = None,
) -> dict:
    """
    Si llega profesional_id, agenda con ese profesional.
    Si llega None (el cliente dijo 'cualquiera') en un negocio multi-profesional,
    elige automáticamente al profesional libre con menor carga del día.
    """
    prof_final = profesional_id
    if not prof_final:
        conn = _get_conn()
        try:
            with conn.cursor() as cur:
                ctx = obtener_contexto_equipo_tenant(cur, int(tenant_id))
        finally:
            conn.close()

        if ctx["es_multi_efectivo"]:
            eleccion = elegir_profesional_disponible_automatico(tenant_id, hora_inicio, duracion_min)
            if not eleccion.get("ok"):
                return eleccion
            prof_final = eleccion["profesional_id"]

    return agendar_cita_respetando_aislamiento(
        tenant_id=tenant_id,
        profesional_id=prof_final,
        cliente_telefono=cliente_telefono,
        cliente_nombre=cliente_nombre,
        servicio_nombre=servicio_nombre,
        hora_inicio=hora_inicio,
        duracion_min=duracion_min,
        monto=monto,
        placa_vehiculo=placa_vehiculo,
        tipo_vehiculo=tipo_vehiculo,
        motivo_consulta=motivo_consulta,
    )


def obtener_resumen_equipo_crm(tenant_id: int, fecha_objetivo: date | None = None) -> dict:
    """
    Lista todos los profesionales del negocio para el panel CRM:
    si descansan hoy, cuántas citas tienen (bot vs walk_in) y su jornada.
    """
    fecha = fecha_objetivo or (datetime.utcnow() + timedelta(hours=-5)).date()
    dia_sem = fecha.weekday()

    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    p.id,
                    p.nombre,
                    COALESCE(p.activo, TRUE),
                    COALESCE(p.dias_descanso_semana, ''),
                    COALESCE(p.horario_inicio_jornada, '08:00'),
                    COALESCE(p.horario_fin_jornada, '19:00'),
                    EXISTS (
                        SELECT 1 FROM descansos_profesional d
                        WHERE d.tenant_id = p.tenant_id
                          AND d.profesional_id = p.id
                          AND d.fecha_descanso = %s
                    ) AS descanso_puntual,
                    (
                        SELECT COUNT(*) FROM citas c
                        WHERE c.tenant_id = p.tenant_id
                          AND c.profesional_id = p.id
                          AND c.estado IS DISTINCT FROM 'cancelada'
                          AND c.hora_inicio IS NOT NULL
                          AND DATE(c.hora_inicio) = %s
                    ) AS total_citas,
                    (
                        SELECT COUNT(*) FROM citas c
                        WHERE c.tenant_id = p.tenant_id
                          AND c.profesional_id = p.id
                          AND c.estado IS DISTINCT FROM 'cancelada'
                          AND COALESCE(c.es_sin_cita, FALSE) = TRUE
                          AND c.hora_inicio IS NOT NULL
                          AND DATE(c.hora_inicio) = %s
                    ) AS total_walk_in
                FROM profesionales p
                WHERE p.tenant_id = %s
                ORDER BY p.id ASC;
                """,
                (fecha, fecha, fecha, int(tenant_id)),
            )
            equipo = []
            for pid, nombre, activo, csv_dias, h_ini, h_fin, desc_punt, tot, tot_wi in cur.fetchall():
                descanso_hoy = bool(desc_punt) or (dia_sem in _parsear_dias_csv(csv_dias))
                equipo.append({
                    "id": int(pid),
                    "nombre": nombre,
                    "activo": bool(activo),
                    "en_descanso_hoy": descanso_hoy,
                    "jornada": f"{h_ini}-{h_fin}",
                    "total_citas": int(tot or 0),
                    "total_walk_in": int(tot_wi or 0),
                })
            return {"ok": True, "fecha": fecha.isoformat(), "equipo": equipo}
    finally:
        conn.close()


def validar_acceso_tenant(tenant_id: int, clave_ingresada: str, es_admin: bool = False) -> dict:
    """Bloquea SOLO el login del panel del cliente por 1 hora; el bot 24/7 nunca se detiene aquí."""
    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT codigo_acceso, intentos_fallidos_clave, bloqueado_hasta, bloqueado_por_admin
                    FROM tenants
                    WHERE id = %s
                    FOR UPDATE;
                    """,
                    (int(tenant_id),),
                )
                row = cur.fetchone()
                if not row:
                    return {"ok": False, "motivo": "tenant_no_encontrado"}

                codigo_hash, intentos, bloqueado_hasta, bloqueado_admin = row
                ahora = datetime.utcnow()
                esta_bloqueado = bool(bloqueado_admin) or (
                    bloqueado_hasta is not None and bloqueado_hasta > ahora
                )

                if esta_bloqueado and not es_admin:
                    return {
                        "ok": False,
                        "motivo": "bloqueado_solo_admin",
                        "bloqueado_hasta": bloqueado_hasta.isoformat() if bloqueado_hasta else None,
                    }

                if es_admin:
                    return {"ok": True, "acceso_admin": True}

                valida = bool(codigo_hash) and check_password_hash(codigo_hash, (clave_ingresada or "").strip())
                if not valida:
                    nuevos_intentos = int(intentos or 0) + 1
                    if nuevos_intentos >= MAX_INTENTOS_CLAVE:
                        hasta = ahora + timedelta(minutes=BLOQUEO_MINUTOS)
                        cur.execute(
                            """
                            UPDATE tenants
                            SET intentos_fallidos_clave = 0,
                                bloqueado_hasta = %s
                            WHERE id = %s;
                            """,
                            (hasta, int(tenant_id)),
                        )
                        return {
                            "ok": False,
                            "motivo": "bloqueado_1_hora",
                            "bloqueado_hasta": hasta.isoformat(),
                        }

                    cur.execute(
                        "UPDATE tenants SET intentos_fallidos_clave = %s WHERE id = %s;",
                        (nuevos_intentos, int(tenant_id)),
                    )
                    return {
                        "ok": False,
                        "motivo": "clave_invalida",
                        "intentos_restantes": MAX_INTENTOS_CLAVE - nuevos_intentos,
                    }

                cur.execute(
                    """
                    UPDATE tenants
                    SET intentos_fallidos_clave = 0,
                        bloqueado_hasta = NULL,
                        bloqueado_por_admin = FALSE
                    WHERE id = %s;
                    """,
                    (int(tenant_id),),
                )
                return {"ok": True, "acceso_admin": False}
    finally:
        conn.close()


def cliente_cambiar_clave_tenant(tenant_id: int, clave_actual: str, clave_nueva: str) -> dict:
    nueva = (clave_nueva or "").strip()
    if len(nueva) < 4:
        return {"ok": False, "motivo": "clave_muy_corta"}

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT codigo_acceso FROM tenants WHERE id = %s FOR UPDATE;",
                    (int(tenant_id),),
                )
                row = cur.fetchone()
                if not row or not row[0]:
                    return {"ok": False, "motivo": "tenant_no_encontrado"}
                if not check_password_hash(row[0], (clave_actual or "").strip()):
                    return {"ok": False, "motivo": "clave_actual_incorrecta"}

                cur.execute(
                    """
                    UPDATE tenants
                    SET codigo_acceso = %s,
                        intentos_fallidos_clave = 0
                    WHERE id = %s;
                    """,
                    (generate_password_hash(nueva), int(tenant_id)),
                )
                return {"ok": True}
    finally:
        conn.close()


def admin_cambiar_clave_sin_actual(tenant_id: int, clave_nueva: str) -> dict:
    nueva = (clave_nueva or "").strip()
    if len(nueva) < 4:
        return {"ok": False, "motivo": "clave_muy_corta"}

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE tenants
                    SET codigo_acceso = %s,
                        intentos_fallidos_clave = 0,
                        bloqueado_hasta = NULL,
                        bloqueado_por_admin = FALSE
                    WHERE id = %s
                    RETURNING id;
                    """,
                    (generate_password_hash(nueva), int(tenant_id)),
                )
                if not cur.fetchone():
                    return {"ok": False, "motivo": "tenant_no_encontrado"}
                cur.execute("DELETE FROM sesiones_tenant_activas WHERE tenant_id = %s;", (int(tenant_id),))
                return {"ok": True}
    finally:
        conn.close()


def abrir_sesion_tenant(tenant_id: int, rol: str, horas_ttl: int = 12) -> dict:
    rol_limpio = "admin" if rol == "admin" else "cliente"
    ahora = datetime.utcnow()
    expira = ahora + timedelta(hours=max(1, int(horas_ttl)))
    token_plano = secrets.token_urlsafe(32)
    token_hash = _hash_token_sesion(token_plano)

    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM tenants WHERE id = %s FOR UPDATE;", (int(tenant_id),))
                if not cur.fetchone():
                    return {"ok": False, "motivo": "tenant_no_encontrado"}

                cur.execute(
                    "DELETE FROM sesiones_tenant_activas WHERE tenant_id = %s AND expira_en <= %s;",
                    (int(tenant_id), ahora),
                )
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM sesiones_tenant_activas
                    WHERE tenant_id = %s AND expira_en > %s;
                    """,
                    (int(tenant_id), ahora),
                )
                activas = int(cur.fetchone()[0] or 0)
                if activas >= MAX_SESIONES_CONCURRENTES:
                    return {
                        "ok": False,
                        "motivo": "limite_2_sesiones_simultaneas",
                        "sesiones_activas": activas,
                    }

                cur.execute(
                    """
                    INSERT INTO sesiones_tenant_activas (tenant_id, rol, token_hash, ultimo_uso, expira_en)
                    VALUES (%s, %s, %s, %s, %s);
                    """,
                    (int(tenant_id), rol_limpio, token_hash, ahora, expira),
                )
                return {"ok": True, "token": token_plano, "expira_en": expira.isoformat()}
    finally:
        conn.close()


def verificar_y_renovar_sesion_tenant(tenant_id: int, token_plano: str, es_admin: bool = False) -> bool:
    if not token_plano:
        return False
    token_hash = _hash_token_sesion(token_plano)
    ahora = datetime.utcnow()
    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT bloqueado_hasta, bloqueado_por_admin FROM tenants WHERE id = %s;",
                    (int(tenant_id),),
                )
                row_t = cur.fetchone()
                if row_t and not es_admin:
                    bloqueado_hasta, bloqueado_admin = row_t
                    if bloqueado_admin or (bloqueado_hasta and bloqueado_hasta > ahora):
                        return False

                cur.execute(
                    """
                    UPDATE sesiones_tenant_activas
                    SET ultimo_uso = %s
                    WHERE tenant_id = %s AND token_hash = %s AND expira_en > %s
                    RETURNING id;
                    """,
                    (ahora, int(tenant_id), token_hash, ahora),
                )
                return cur.fetchone() is not None
    finally:
        conn.close()


def cerrar_sesion_tenant(tenant_id: int, token_plano: str) -> None:
    if not token_plano:
        return
    token_hash = _hash_token_sesion(token_plano)
    conn = _get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM sesiones_tenant_activas WHERE tenant_id = %s AND token_hash = %s;",
                    (int(tenant_id), token_hash),
                )
    finally:
        conn.close()
