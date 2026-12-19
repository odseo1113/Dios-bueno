import os
import psycopg2

DATABASE_URL = os.getenv("DATABASE_URL")


def conectar():
    if not DATABASE_URL:
        raise ValueError("DATABASE_URL no configurada.")
    return psycopg2.connect(DATABASE_URL)


def normalizar_numero(numero):
    if not numero:
        return ""
    limpio = str(numero).replace("whatsapp:", "").replace("+", "").strip()
    return "".join(c for c in limpio if c.isdigit())


def _inferir_tipo_negocio(nombre):
    texto = (nombre or "").lower()
    if any(p in texto for p in ["conjunto", "residencial", "condominio", "torre", "apartamento", "apto", "porteria", "portería"]):
        return "conjunto"
    if any(p in texto for p in ["canina", "perro", "mascota", "dog", "pet"]):
        return "canina"
    if any(p in texto for p in ["odont", "dental", "ortodoncia", "clinica", "clínica"]):
        return "odontologia"
    if any(p in texto for p in ["hotel", "hostal", "posada", "hospedaje"]):
        return "hotel"
    return "salon"


def _obtener_columnas_tabla(cursor, tabla):
    cursor.execute("""
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s
    """, (tabla,))
    return {row[0] for row in cursor.fetchall()}


def _col_usuario(cols):
    for c in ("username", "nombre_usuario"):
        if c in cols:
            return c
    return "username"


def _col_clave(cols):
    for c in ("password", "contraseña", "contrasena"):
        if c in cols:
            return c
    return "password"


def _asegurar_id_serial(cursor, tabla):
    cols = _obtener_columnas_tabla(cursor, tabla)
    cursor.execute("""
        SELECT COUNT(*)
        FROM information_schema.table_constraints
        WHERE table_schema = 'public'
          AND table_name = %s
          AND constraint_type = 'PRIMARY KEY'
    """, (tabla,))
    tiene_pk = cursor.fetchone()[0] > 0

    if "id" not in cols:
        pk_sql = "" if tiene_pk else " PRIMARY KEY"
        cursor.execute(f"ALTER TABLE {tabla} ADD COLUMN id SERIAL{pk_sql}")
        return

    cursor.execute("SELECT pg_get_serial_sequence(%s, 'id')", (tabla,))
    seq = cursor.fetchone()[0]
    if not seq:
        cursor.execute(f"CREATE SEQUENCE IF NOT EXISTS {tabla}_id_seq")
        cursor.execute(f"""
            SELECT setval('{tabla}_id_seq', COALESCE((SELECT MAX(id) FROM {tabla}), 1), true)
        """)
        cursor.execute(f"""
            ALTER TABLE {tabla} ALTER COLUMN id SET DEFAULT nextval('{tabla}_id_seq')
        """)
        cursor.execute(f"ALTER SEQUENCE {tabla}_id_seq OWNED BY {tabla}.id")


def init_db():
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS businesses (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                nombre TEXT,
                tipo TEXT,
                whatsapp_number TEXT,
                tiene_multiples_profesionales BOOLEAN NOT NULL DEFAULT FALSE,
                modo_asignacion VARCHAR(30) NOT NULL DEFAULT 'ninguno',
                creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for col, ddl in [
            ("name", "TEXT"),
            ("nombre", "TEXT"),
            ("tipo", "TEXT"),
            ("whatsapp_number", "TEXT"),
            ("tiene_multiples_profesionales", "BOOLEAN NOT NULL DEFAULT FALSE"),
            ("modo_asignacion", "VARCHAR(30) NOT NULL DEFAULT 'ninguno'"),
            ("creado", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
        ]:
            cursor.execute(f"ALTER TABLE businesses ADD COLUMN IF NOT EXISTS {col} {ddl}")
        cursor.execute("ALTER TABLE businesses DROP CONSTRAINT IF EXISTS businesses_whatsapp_number_key")
        _asegurar_id_serial(cursor, "businesses")
        cursor.execute("""
            UPDATE businesses
            SET name = COALESCE(NULLIF(name, ''), NULLIF(nombre, ''), 'Negocio ' || id)
            WHERE name IS NULL OR name = ''
        """)
        cursor.execute("""
            UPDATE businesses
            SET tipo = COALESCE(NULLIF(tipo, ''), 'general')
            WHERE tipo IS NULL OR tipo = ''
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tenants (
                id SERIAL PRIMARY KEY,
                nombre TEXT NOT NULL,
                tipo_nicho VARCHAR(40) NOT NULL DEFAULT 'salon',
                demo_activo BOOLEAN NOT NULL DEFAULT FALSE,
                creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for col, ddl in [
            ("nombre", "TEXT"),
            ("tipo_nicho", "VARCHAR(40) DEFAULT 'salon'"),
            ("demo_activo", "BOOLEAN DEFAULT FALSE"),
            ("creado", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
        ]:
            cursor.execute(f"ALTER TABLE tenants ADD COLUMN IF NOT EXISTS {col} {ddl}")
        _asegurar_id_serial(cursor, "tenants")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS numeros_twilio (
                id SERIAL PRIMARY KEY,
                numero TEXT UNIQUE NOT NULL,
                en_uso BOOLEAN DEFAULT FALSE
            )
        """)
        _asegurar_id_serial(cursor, "numeros_twilio")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS cuentas (
                id SERIAL PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                numero_twilio TEXT,
                numero_cliente TEXT,
                business_id INTEGER REFERENCES businesses(id) ON DELETE CASCADE,
                creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for col, ddl in [
            ("numero_twilio", "TEXT"),
            ("numero_cliente", "TEXT"),
            ("business_id", "INTEGER"),
            ("creado", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
        ]:
            cursor.execute(f"ALTER TABLE cuentas ADD COLUMN IF NOT EXISTS {col} {ddl}")
        _asegurar_id_serial(cursor, "cuentas")

        cols_cuentas = _obtener_columnas_tabla(cursor, "cuentas")
        col_u = _col_usuario(cols_cuentas)
        if col_u in cols_cuentas:
            cursor.execute(f"""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_cuentas_{col_u}_unique
                ON cuentas ({col_u})
            """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS respuestas (
                id SERIAL PRIMARY KEY,
                tipo TEXT NOT NULL,
                palabra TEXT NOT NULL,
                respuesta TEXT NOT NULL,
                business_id INTEGER REFERENCES businesses(id) ON DELETE CASCADE,
                UNIQUE (tipo, palabra, business_id)
            )
        """)
        cursor.execute("ALTER TABLE respuestas ADD COLUMN IF NOT EXISTS business_id INTEGER")
        _asegurar_id_serial(cursor, "respuestas")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS clientes (
                id SERIAL PRIMARY KEY,
                numero TEXT NOT NULL,
                nombre TEXT,
                negocio TEXT,
                business_id INTEGER REFERENCES businesses(id) ON DELETE CASCADE,
                ultimo_mensaje TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (numero, business_id)
            )
        """)
        for col, ddl in [
            ("nombre", "TEXT"),
            ("negocio", "TEXT"),
            ("business_id", "INTEGER"),
            ("ultimo_mensaje", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
        ]:
            cursor.execute(f"ALTER TABLE clientes ADD COLUMN IF NOT EXISTS {col} {ddl}")
        cursor.execute("ALTER TABLE clientes DROP CONSTRAINT IF EXISTS clientes_numero_key")
        _asegurar_id_serial(cursor, "clientes")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS mensajes (
                id SERIAL PRIMARY KEY,
                cliente TEXT NOT NULL,
                negocio TEXT,
                mensaje TEXT NOT NULL,
                es_bot BOOLEAN DEFAULT FALSE,
                business_id INTEGER REFERENCES businesses(id) ON DELETE CASCADE,
                fecha TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for col, ddl in [
            ("cliente", "TEXT"),
            ("negocio", "TEXT"),
            ("business_id", "INTEGER"),
            ("fecha", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
        ]:
            cursor.execute(f"ALTER TABLE mensajes ADD COLUMN IF NOT EXISTS {col} {ddl}")
        _asegurar_id_serial(cursor, "mensajes")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS estados (
                id SERIAL PRIMARY KEY,
                cliente TEXT NOT NULL,
                negocio TEXT,
                estado TEXT NOT NULL,
                business_id INTEGER REFERENCES businesses(id) ON DELETE CASCADE,
                actualizado TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (cliente, business_id)
            )
        """)
        for col, ddl in [
            ("cliente", "TEXT"),
            ("negocio", "TEXT"),
            ("business_id", "INTEGER"),
            ("actualizado", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
        ]:
            cursor.execute(f"ALTER TABLE estados ADD COLUMN IF NOT EXISTS {col} {ddl}")
        cols_estados = _obtener_columnas_tabla(cursor, "estados")
        if "numero" in cols_estados:
            cursor.execute("ALTER TABLE estados ALTER COLUMN numero DROP NOT NULL")
        _asegurar_id_serial(cursor, "estados")
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_estados_cliente_business_id
            ON estados (cliente, business_id)
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS profesionales (
                id SERIAL PRIMARY KEY,
                business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
                nombre VARCHAR(120) NOT NULL,
                especialidad_o_area VARCHAR(100),
                activo BOOLEAN NOT NULL DEFAULT TRUE,
                ultima_asignacion TIMESTAMP DEFAULT NULL,
                creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        _asegurar_id_serial(cursor, "profesionales")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS citas (
                id SERIAL PRIMARY KEY,
                cliente TEXT NOT NULL,
                negocio TEXT,
                servicio TEXT,
                precio NUMERIC(12, 2) DEFAULT 0,
                fecha TEXT NOT NULL,
                estado TEXT DEFAULT 'pendiente',
                business_id INTEGER REFERENCES businesses(id) ON DELETE CASCADE,
                profesional_id INTEGER REFERENCES profesionales(id) ON DELETE SET NULL,
                creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for col, ddl in [
            ("cliente", "TEXT"),
            ("negocio", "TEXT"),
            ("servicio", "TEXT"),
            ("precio", "NUMERIC(12, 2) DEFAULT 0"),
            ("estado", "TEXT DEFAULT 'pendiente'"),
            ("business_id", "INTEGER"),
            ("profesional_id", "INTEGER REFERENCES profesionales(id) ON DELETE SET NULL"),
            ("creado", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
        ]:
            cursor.execute(f"ALTER TABLE citas ADD COLUMN IF NOT EXISTS {col} {ddl}")
        _asegurar_id_serial(cursor, "citas")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS servicios (
                id SERIAL PRIMARY KEY,
                business_id INTEGER REFERENCES businesses(id) ON DELETE CASCADE,
                nombre TEXT NOT NULL,
                precio NUMERIC(12, 2) NOT NULL DEFAULT 0,
                orden INTEGER DEFAULT 1,
                activo BOOLEAN DEFAULT TRUE
            )
        """)
        for col, ddl in [
            ("business_id", "INTEGER"),
            ("nombre", "TEXT"),
            ("precio", "NUMERIC(12, 2) NOT NULL DEFAULT 0"),
            ("orden", "INTEGER DEFAULT 1"),
            ("activo", "BOOLEAN DEFAULT TRUE"),
        ]:
            cursor.execute(f"ALTER TABLE servicios ADD COLUMN IF NOT EXISTS {col} {ddl}")
        _asegurar_id_serial(cursor, "servicios")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS profesional_servicios (
                profesional_id INTEGER NOT NULL REFERENCES profesionales(id) ON DELETE CASCADE,
                servicio_id INTEGER NOT NULL REFERENCES servicios(id) ON DELETE CASCADE,
                PRIMARY KEY (profesional_id, servicio_id)
            )
        """)

        cols = _obtener_columnas_tabla(cursor, "businesses")
        campos_base = ["id"]
        valores_base = [1]
        for c, v in [
            ("name", "Negocio Principal"),
            ("nombre", "Negocio Principal"),
            ("tipo", "general"),
            ("whatsapp_number", "573229252177"),
            ("tiene_multiples_profesionales", False),
            ("modo_asignacion", "ninguno"),
        ]:
            if c in cols:
                campos_base.append(c)
                valores_base.append(v)

        ph = ", ".join(["%s"] * len(campos_base))
        cursor.execute(f"""
            INSERT INTO businesses ({", ".join(campos_base)})
            VALUES ({ph})
            ON CONFLICT (id) DO NOTHING
        """, valores_base)

        cursor.execute("""
            SELECT setval(
                pg_get_serial_sequence('businesses', 'id'),
                COALESCE((SELECT MAX(id) FROM businesses), 1),
                true
            )
        """)

        cursor.execute("""
            INSERT INTO tenants (id, nombre, tipo_nicho, demo_activo)
            SELECT
                id,
                COALESCE(NULLIF(name, ''), NULLIF(nombre, ''), 'Negocio ' || id),
                CASE
                    WHEN LOWER(COALESCE(tipo, '') || ' ' || COALESCE(name, '') || ' ' || COALESCE(nombre, ''))
                         ~ '(conjunto|residencial|condominio|torre|apartamento|apto|porteria|portería)'
                        THEN 'conjunto'
                    WHEN LOWER(COALESCE(tipo, '') || ' ' || COALESCE(name, '') || ' ' || COALESCE(nombre, ''))
                         ~ '(canina|perro|mascota|dog|pet)'
                        THEN 'canina'
                    WHEN LOWER(COALESCE(tipo, '') || ' ' || COALESCE(name, '') || ' ' || COALESCE(nombre, ''))
                         ~ '(odont|dental|ortodoncia|clinica|clínica)'
                        THEN 'odontologia'
                    WHEN LOWER(COALESCE(tipo, '') || ' ' || COALESCE(name, '') || ' ' || COALESCE(nombre, ''))
                         ~ '(hotel|hostal|posada|hospedaje)'
                        THEN 'hotel'
                    ELSE 'salon'
                END,
                (id = 1)
            FROM businesses
            ON CONFLICT (id) DO NOTHING
        """)
        cursor.execute("""
            INSERT INTO tenants (nombre, tipo_nicho, demo_activo)
            SELECT 'Conjunto Residencial Demo', 'conjunto', FALSE
            WHERE NOT EXISTS (SELECT 1 FROM tenants WHERE tipo_nicho = 'conjunto')
        """)
        cursor.execute("""
            SELECT setval(
                pg_get_serial_sequence('tenants', 'id'),
                COALESCE((SELECT MAX(id) FROM tenants), 1),
                true
            )
        """)

        cursor.execute("""
            INSERT INTO numeros_twilio (numero, en_uso)
            VALUES ('573229252177', FALSE)
            ON CONFLICT (numero) DO NOTHING
        """)
        conn.commit()
        print("✅ Base de datos inicializada correctamente.")
    except Exception as e:
        conn.rollback()
        print(f"❌ Error inicializando DB: {e}")
    finally:
        cursor.close()
        conn.close()


def obtener_config_equipo(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT COALESCE(tiene_multiples_profesionales, FALSE),
                   COALESCE(modo_asignacion, 'ninguno')
            FROM businesses
            WHERE id = %s
        """, (business_id,))
        row = cursor.fetchone()
        if not row:
            return False, "ninguno"
        tiene_multiples = bool(row[0])
        modo = row[1] if tiene_multiples else "ninguno"
        return tiene_multiples, modo
    finally:
        cursor.close()
        conn.close()


def configurar_equipo_negocio(business_id, tiene_multiples, modo_asignacion="seleccion_cliente"):
    tiene_multiples = bool(tiene_multiples)
    modo_final = "ninguno" if not tiene_multiples else modo_asignacion
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            UPDATE businesses
            SET tiene_multiples_profesionales = %s,
                modo_asignacion = %s
            WHERE id = %s
        """, (tiene_multiples, modo_final, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def listar_profesionales(business_id, servicio_id=None, solo_activos=True):
    conn = conectar()
    cursor = conn.cursor()
    try:
        sql = """
            SELECT p.id, p.nombre, p.especialidad_o_area, p.activo, p.ultima_asignacion
            FROM profesionales p
        """
        joins = []
        wheres = ["p.business_id = %s"]
        params = [business_id]

        if servicio_id is not None:
            joins.append("JOIN profesional_servicios ps ON ps.profesional_id = p.id")
            wheres.append("ps.servicio_id = %s")
            params.append(servicio_id)

        if solo_activos:
            wheres.append("p.activo = TRUE")

        if joins:
            sql += " " + " ".join(joins)
        sql += " WHERE " + " AND ".join(wheres)
        sql += " ORDER BY p.id ASC"

        cursor.execute(sql, tuple(params))
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()


def agregar_profesional(business_id, nombre, especialidad_o_area=None):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO profesionales (business_id, nombre, especialidad_o_area, activo)
            VALUES (%s, %s, %s, TRUE)
            RETURNING id
        """, (
            business_id,
            nombre.strip(),
            especialidad_o_area.strip() if especialidad_o_area else None,
        ))
        prof_id = cursor.fetchone()[0]
        conn.commit()
        return prof_id
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def obtener_numero_disponible():
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT numero FROM numeros_twilio
            WHERE en_uso = FALSE ORDER BY id ASC LIMIT 1
        """)
        res = cursor.fetchone()
        if res:
            numero = normalizar_numero(res[0])
            cursor.execute("UPDATE numeros_twilio SET en_uso = TRUE WHERE numero = %s", (numero,))
            conn.commit()
            return numero

        cursor.execute("SELECT numero FROM numeros_twilio ORDER BY id ASC LIMIT 1")
        fb = cursor.fetchone()
        numero_base = normalizar_numero(fb[0]) if fb else "573229252177"
        cursor.execute("""
            INSERT INTO numeros_twilio (numero, en_uso) VALUES (%s, TRUE)
            ON CONFLICT (numero) DO NOTHING
        """, (numero_base,))
        conn.commit()
        return numero_base
    except Exception:
        conn.rollback()
        return "573229252177"
    finally:
        cursor.close()
        conn.close()


def crear_negocio(nombre, whatsapp_number, tiene_multiples_profesionales=False, modo_asignacion="ninguno"):
    whatsapp_number = normalizar_numero(whatsapp_number)
    tipo_inferido = _inferir_tipo_negocio(nombre)
    tiene_multiples = bool(tiene_multiples_profesionales)
    modo_final = "ninguno" if not tiene_multiples else modo_asignacion
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("ALTER TABLE businesses DROP CONSTRAINT IF EXISTS businesses_whatsapp_number_key")
        conn.commit()
        cols = _obtener_columnas_tabla(cursor, "businesses")
        campos, valores = [], []
        for c, v in [
            ("name", nombre),
            ("nombre", nombre),
            ("tipo", tipo_inferido),
            ("whatsapp_number", whatsapp_number),
            ("tiene_multiples_profesionales", tiene_multiples),
            ("modo_asignacion", modo_final),
        ]:
            if c in cols:
                campos.append(c)
                valores.append(v)
        if not campos:
            campos = ["name", "tipo", "whatsapp_number"]
            valores = [nombre, tipo_inferido, whatsapp_number]
        ph = ", ".join(["%s"] * len(campos))
        cursor.execute(f"""
            INSERT INTO businesses ({", ".join(campos)}) VALUES ({ph}) RETURNING id
        """, valores)
        biz_id = cursor.fetchone()[0]

        cursor.execute("""
            INSERT INTO tenants (id, nombre, tipo_nicho, demo_activo)
            VALUES (%s, %s, %s, FALSE)
            ON CONFLICT (id) DO UPDATE SET
                nombre = EXCLUDED.nombre,
                tipo_nicho = EXCLUDED.tipo_nicho
        """, (biz_id, nombre, tipo_inferido))
        cursor.execute("""
            SELECT setval(
                pg_get_serial_sequence('tenants', 'id'),
                COALESCE((SELECT MAX(id) FROM tenants), 1),
                true
            )
        """)
        conn.commit()
        return biz_id
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def crear_cuenta(username, password, numero_twilio, numero_cliente=None, business_id=None):
    numero_twilio = normalizar_numero(numero_twilio)
    numero_cliente = normalizar_numero(numero_cliente) if numero_cliente else numero_twilio
    if business_id is None:
        business_id = crear_negocio(username, numero_twilio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "cuentas")
        col_u = _col_usuario(cols)
        col_p = _col_clave(cols)
        datos = {col_u: username, col_p: password}
        if "numero_twilio" in cols:
            datos["numero_twilio"] = numero_twilio
        if "numero_cliente" in cols:
            datos["numero_cliente"] = numero_cliente
        if "business_id" in cols:
            datos["business_id"] = business_id

        cursor.execute(
            f"SELECT 1 FROM cuentas WHERE LOWER(TRIM({col_u})) = LOWER(TRIM(%s)) LIMIT 1",
            (username,)
        )
        if cursor.fetchone():
            sets = [f"{k} = %s" for k in datos if k != col_u]
            vals = [v for k, v in datos.items() if k != col_u] + [username.strip()]
            cursor.execute(
                f"UPDATE cuentas SET {', '.join(sets)} WHERE LOWER(TRIM({col_u})) = LOWER(TRIM(%s))",
                vals
            )
        else:
            ph = ", ".join(["%s"] * len(datos))
            cursor.execute(
                f"INSERT INTO cuentas ({', '.join(datos.keys())}) VALUES ({ph})",
                list(datos.values())
            )
        conn.commit()
        return business_id
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def validar_login(username, password):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "cuentas")
        col_u = _col_usuario(cols)
        col_p = _col_clave(cols)
        col_id = "id" if "id" in cols else "1"
        col_num = "numero_twilio" if "numero_twilio" in cols else ("numero_cliente" if "numero_cliente" in cols else f"'{username}'")
        col_biz = "business_id" if "business_id" in cols else "1"
        cursor.execute(f"""
            SELECT {col_id}, {col_u}, {col_num}, {col_biz}
            FROM cuentas
            WHERE LOWER(TRIM({col_u})) = LOWER(TRIM(%s)) AND {col_p} = %s
            ORDER BY ctid DESC LIMIT 1
        """, (username, password))
        return cursor.fetchone()
    finally:
        cursor.close()
        conn.close()


def inicializar_servicios_defecto(business_id, es_canina=False):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT COUNT(*) FROM servicios WHERE business_id = %s", (business_id,))
        if cursor.fetchone()[0] > 0:
            return
        items = [
            ("Baño completo", 25000, 1),
            ("Corte de pelo", 30000, 2),
            ("Corte de uñas", 12000, 3),
            ("Limpieza de oídos", 12000, 4),
            ("Combo completo (Baño + Corte + Uñas + Oídos)", 45000, 5),
        ] if es_canina else [
            ("Corte de cabello", 20000, 1),
            ("Corte + Barba", 30000, 2),
            ("Solo Barba", 15000, 3),
            ("Cepillado / Planchado", 25000, 4),
            ("Colorimetría / Tratamientos capilares", 45000, 5),
            ("Manicure y pedicure", 22000, 6),
        ]
        for nombre, precio, orden in items:
            cursor.execute("""
                INSERT INTO servicios (business_id, nombre, precio, orden, activo)
                VALUES (%s, %s, %s, %s, TRUE)
            """, (business_id, nombre, precio, orden))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def listar_servicios(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT id, nombre, precio, orden
            FROM servicios WHERE business_id = %s AND activo = TRUE
            ORDER BY orden ASC, id ASC
        """, (business_id,))
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()


def agregar_servicio(business_id, nombre, precio):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT COALESCE(MAX(orden), 0) + 1 FROM servicios WHERE business_id = %s", (business_id,))
        orden = cursor.fetchone()[0]
        cursor.execute("""
            INSERT INTO servicios (business_id, nombre, precio, orden, activo)
            VALUES (%s, %s, %s, %s, TRUE)
        """, (business_id, nombre.strip(), float(precio), orden))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def eliminar_servicio(servicio_id, business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM servicios WHERE id = %s AND business_id = %s", (servicio_id, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def guardar_respuesta(tipo, palabra, respuesta, business_id=1):
    tipo = normalizar_numero(tipo)
    palabra = palabra.strip().lower()
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT 1 FROM respuestas WHERE palabra = %s AND business_id = %s LIMIT 1
        """, (palabra, business_id))
        if cursor.fetchone():
            cursor.execute("""
                UPDATE respuestas SET tipo = %s, respuesta = %s
                WHERE palabra = %s AND business_id = %s
            """, (tipo, respuesta, palabra, business_id))
        else:
            cursor.execute("""
                INSERT INTO respuestas (tipo, palabra, respuesta, business_id)
                VALUES (%s, %s, %s, %s)
            """, (tipo, palabra, respuesta, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def obtener_respuesta(tipo, palabra, business_id=None):
    tipo = normalizar_numero(tipo)
    palabra = palabra.strip().lower()
    conn = conectar()
    cursor = conn.cursor()
    try:
        if business_id is not None:
            cursor.execute("""
                SELECT respuesta FROM respuestas
                WHERE palabra = %s AND business_id = %s
                ORDER BY ctid DESC LIMIT 1
            """, (palabra, business_id))
            res = cursor.fetchone()
            return res[0] if res else None

        cursor.execute("""
            SELECT respuesta FROM respuestas
            WHERE palabra = %s AND (tipo = %s OR tipo LIKE %s)
            ORDER BY ctid DESC LIMIT 1
        """, (palabra, tipo, f"%{tipo[-10:]}" if len(tipo) >= 10 else tipo))
        res = cursor.fetchone()
        return res[0] if res else None
    finally:
        cursor.close()
        conn.close()


def listar_respuestas(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "respuestas")
        col_id = "id" if "id" in cols else "0"
        cursor.execute(f"""
            SELECT {col_id}, palabra, respuesta FROM respuestas
            WHERE business_id = %s ORDER BY palabra ASC
        """, (business_id,))
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()


def eliminar_respuesta(respuesta_id, business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM respuestas WHERE id = %s AND business_id = %s", (respuesta_id, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def registrar_cliente(numero, negocio, business_id=1, nombre=None, forzar_negocio=False):
    numero = normalizar_numero(numero)
    negocio = normalizar_numero(negocio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        if forzar_negocio:
            cursor.execute("DELETE FROM clientes WHERE numero = %s", (numero,))
            cursor.execute("""
                INSERT INTO clientes (numero, nombre, negocio, business_id, ultimo_mensaje)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
            """, (numero, nombre, negocio, business_id))
        else:
            cursor.execute("""
                INSERT INTO clientes (numero, nombre, negocio, business_id, ultimo_mensaje)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (numero, business_id)
                DO UPDATE SET
                    nombre = COALESCE(EXCLUDED.nombre, clientes.nombre),
                    negocio = COALESCE(EXCLUDED.negocio, clientes.negocio),
                    ultimo_mensaje = CURRENT_TIMESTAMP
            """, (numero, nombre, negocio, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def obtener_negocio_por_cliente(numero):
    numero = normalizar_numero(numero)
    if not numero:
        return None
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT business_id, negocio FROM clientes
            WHERE numero = %s AND business_id IS NOT NULL
            ORDER BY ultimo_mensaje DESC NULLS LAST, id DESC LIMIT 1
        """, (numero,))
        return cursor.fetchone()
    finally:
        cursor.close()
        conn.close()


def listar_clientes(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT id, numero, nombre, ultimo_mensaje FROM clientes
            WHERE business_id = %s ORDER BY ultimo_mensaje DESC NULLS LAST, id DESC
        """, (business_id,))
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()


def guardar_mensaje(cliente, negocio, mensaje, es_bot=False, business_id=1):
    cliente = normalizar_numero(cliente)
    negocio = normalizar_numero(negocio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO mensajes (cliente, negocio, mensaje, es_bot, business_id, fecha)
            VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
        """, (cliente, negocio, mensaje or "", bool(es_bot), business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def establecer_estado(cliente, negocio, estado, business_id=1):
    cliente = normalizar_numero(cliente)
    negocio = normalizar_numero(negocio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols_estados = _obtener_columnas_tabla(cursor, "estados")
        tiene_numero = "numero" in cols_estados

        if tiene_numero:
            cursor.execute("""
                UPDATE estados
                SET numero = COALESCE(numero, %s),
                    cliente = %s,
                    negocio = %s,
                    estado = %s,
                    actualizado = CURRENT_TIMESTAMP
                WHERE (cliente = %s OR numero = %s) AND business_id = %s
            """, (cliente, cliente, negocio, estado, cliente, cliente, business_id))
        else:
            cursor.execute("""
                UPDATE estados
                SET negocio = %s, estado = %s, actualizado = CURRENT_TIMESTAMP
                WHERE cliente = %s AND business_id = %s
            """, (negocio, estado, cliente, business_id))

        if cursor.rowcount == 0:
            if tiene_numero:
                cursor.execute("""
                    INSERT INTO estados (numero, cliente, negocio, estado, business_id, actualizado)
                    VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                """, (cliente, cliente, negocio, estado, business_id))
            else:
                cursor.execute("""
                    INSERT INTO estados (cliente, negocio, estado, business_id, actualizado)
                    VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                """, (cliente, negocio, estado, business_id))

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def obtener_estado(cliente, business_id=1):
    cliente = normalizar_numero(cliente)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT estado FROM estados
            WHERE cliente = %s AND business_id = %s
            ORDER BY actualizado DESC NULLS LAST, id DESC LIMIT 1
        """, (cliente, business_id))
        row = cursor.fetchone()
        return row[0] if row else None
    finally:
        cursor.close()
        conn.close()


def limpiar_estado(cliente, business_id=1):
    cliente = normalizar_numero(cliente)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM estados WHERE cliente = %s AND business_id = %s", (cliente, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def guardar_cita(cliente, negocio, fecha, business_id=1, servicio=None, precio=0, estado="pendiente", profesional_id=None):
    cliente = normalizar_numero(cliente) or (cliente or "Cliente")
    negocio = normalizar_numero(negocio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            INSERT INTO citas (cliente, negocio, servicio, precio, fecha, estado, business_id, profesional_id, creado)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
        """, (cliente, negocio, servicio, float(precio or 0), fecha, estado, business_id, profesional_id))
        if profesional_id is not None:
            cursor.execute("""
                UPDATE profesionales
                SET ultima_asignacion = CURRENT_TIMESTAMP
                WHERE id = %s AND business_id = %s
            """, (profesional_id, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def actualizar_estado_cita(cita_id, nuevo_estado, business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            UPDATE citas SET estado = %s WHERE id = %s AND business_id = %s
        """, (nuevo_estado, cita_id, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def listar_citas(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT id, cliente, servicio, precio, fecha, estado, creado
            FROM citas WHERE business_id = %s ORDER BY id DESC
        """, (business_id,))
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()


def listar_citas_con_profesional(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT c.id, c.cliente, c.servicio, c.precio, c.fecha, c.estado, c.creado,
                   c.profesional_id, p.nombre
            FROM citas c
            LEFT JOIN profesionales p ON p.id = c.profesional_id
            WHERE c.business_id = %s
            ORDER BY c.id DESC
        """, (business_id,))
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()


def obtener_resumen_ingresos(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT
                COALESCE(SUM(CASE
                    WHEN estado = 'completada' AND DATE(creado AT TIME ZONE 'UTC') = CURRENT_DATE
                    THEN COALESCE(precio, 0) ELSE 0
                END), 0),
                COALESCE(SUM(CASE
                    WHEN estado = 'pendiente' AND DATE(creado AT TIME ZONE 'UTC') = CURRENT_DATE
                    THEN COALESCE(precio, 0) ELSE 0
                END), 0),
                COALESCE(COUNT(CASE
                    WHEN estado != 'cancelada' AND DATE(creado AT TIME ZONE 'UTC') = CURRENT_DATE
                    THEN 1
                END), 0),
                COALESCE(SUM(CASE
                    WHEN estado = 'completada'
                    THEN COALESCE(precio, 0) ELSE 0
                END), 0)
            FROM citas WHERE business_id = %s
        """, (business_id,))
        row = cursor.fetchone() or (0, 0, 0, 0)
        return {
            "cobrado_hoy": float(row[0] or 0),
            "pendiente_hoy": float(row[1] or 0),
            "citas_hoy": int(row[2] or 0),
            "cobrado_total": float(row[3] or 0),
        }
    finally:
        cursor.close()
        conn.close()
