import os
import psycopg2

DATABASE_URL = os.getenv("DATABASE_URL")


def conectar():
    if not DATABASE_URL:
        raise ValueError("❌ DATABASE_URL no está configurada en las variables de entorno.")
    return psycopg2.connect(DATABASE_URL)


def normalizar_numero(numero):
    if not numero:
        return ""
    limpio = str(numero).replace("whatsapp:", "").replace("+", "").strip()
    return "".join(c for c in limpio if c.isdigit())


def _inferir_tipo_negocio(nombre):
    texto = (nombre or "").lower()
    if any(p in texto for p in ["canina", "perro", "mascota", "dog", "pet"]):
        return "canina"
    return "salon"


def _obtener_columnas_tabla(cursor, tabla):
    cursor.execute("""
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s
    """, (tabla,))
    return {row[0] for row in cursor.fetchall()}


def _col_usuario(cols):
    if "username" in cols:
        return "username"
    if "nombre_usuario" in cols:
        return "nombre_usuario"
    return "username"


def _col_clave(cols):
    if "password" in cols:
        return "password"
    if "contraseña" in cols:
        return "contraseña"
    if "contrasena" in cols:
        return "contrasena"
    return "password"


def _columnas_contacto_presentes(cols):
    candidatos = ["cliente", "numero", "telefono", "usuario", "from_number"]
    presentes = [c for c in candidatos if c in cols]
    return presentes if presentes else ["cliente"]


def _condicion_contacto(cols, cliente, params):
    presentes = [c for c in ["cliente", "numero", "telefono", "usuario", "from_number"] if c in cols]
    if not presentes:
        params.append(cliente)
        return "cliente = %s"
    partes = []
    for c in presentes:
        partes.append(f"{c} = %s")
        params.append(cliente)
    return "(" + " OR ".join(partes) + ")"


def init_db():
    conn = conectar()
    cursor = conn.cursor()
    try:
        # 1. Tabla de negocios (SaaS core)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS businesses (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                nombre TEXT,
                tipo TEXT,
                whatsapp_number TEXT,
                creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("ALTER TABLE businesses ADD COLUMN IF NOT EXISTS name TEXT")
        cursor.execute("ALTER TABLE businesses ADD COLUMN IF NOT EXISTS nombre TEXT")
        cursor.execute("ALTER TABLE businesses ADD COLUMN IF NOT EXISTS tipo TEXT")
        cursor.execute("ALTER TABLE businesses ADD COLUMN IF NOT EXISTS whatsapp_number TEXT")
        cursor.execute("ALTER TABLE businesses ADD COLUMN IF NOT EXISTS creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        cursor.execute("ALTER TABLE businesses DROP CONSTRAINT IF EXISTS businesses_whatsapp_number_key")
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

        # 2. Tabla de números Twilio
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS numeros_twilio (
                id SERIAL PRIMARY KEY,
                numero TEXT UNIQUE NOT NULL,
                en_uso BOOLEAN DEFAULT FALSE
            )
        """)

        # 3. Tabla de cuentas (usuarios del panel)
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
        cursor.execute("ALTER TABLE cuentas ADD COLUMN IF NOT EXISTS numero_twilio TEXT")
        cursor.execute("ALTER TABLE cuentas ADD COLUMN IF NOT EXISTS numero_cliente TEXT")
        cursor.execute("ALTER TABLE cuentas ADD COLUMN IF NOT EXISTS business_id INTEGER")

        cols_cuentas = _obtener_columnas_tabla(cursor, "cuentas")
        col_u = _col_usuario(cols_cuentas)
        if col_u in cols_cuentas:
            cursor.execute(f"""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_cuentas_{col_u}_unique
                ON cuentas ({col_u})
            """)

        # 4. Tabla de respuestas (plantillas)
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

        # 5. Tabla de clientes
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
        cursor.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS nombre TEXT")
        cursor.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS negocio TEXT")
        cursor.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS business_id INTEGER")
        cursor.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS ultimo_mensaje TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        cursor.execute("ALTER TABLE clientes DROP CONSTRAINT IF EXISTS clientes_numero_key")

        # 6. Tabla de mensajes (historial)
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
        cursor.execute("ALTER TABLE mensajes ADD COLUMN IF NOT EXISTS cliente TEXT")
        cursor.execute("ALTER TABLE mensajes ADD COLUMN IF NOT EXISTS negocio TEXT")
        cursor.execute("ALTER TABLE mensajes ADD COLUMN IF NOT EXISTS business_id INTEGER")

        # 7. Tabla de estados de conversación (flujo de citas)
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
        cursor.execute("ALTER TABLE estados ADD COLUMN IF NOT EXISTS cliente TEXT")
        cursor.execute("ALTER TABLE estados ADD COLUMN IF NOT EXISTS negocio TEXT")
        cursor.execute("ALTER TABLE estados ADD COLUMN IF NOT EXISTS business_id INTEGER")
        cursor.execute("ALTER TABLE estados ADD COLUMN IF NOT EXISTS actualizado TIMESTAMP DEFAULT CURRENT_TIMESTAMP")

        # 8. Tabla de citas
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS citas (
                id SERIAL PRIMARY KEY,
                cliente TEXT NOT NULL,
                negocio TEXT,
                fecha TEXT NOT NULL,
                estado TEXT DEFAULT 'pendiente',
                business_id INTEGER REFERENCES businesses(id) ON DELETE CASCADE,
                creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("ALTER TABLE citas ADD COLUMN IF NOT EXISTS cliente TEXT")
        cursor.execute("ALTER TABLE citas ADD COLUMN IF NOT EXISTS negocio TEXT")
        cursor.execute("ALTER TABLE citas ADD COLUMN IF NOT EXISTS business_id INTEGER")

        cols = _obtener_columnas_tabla(cursor, "businesses")
        campos_base = ["id"]
        valores_base = [1]

        if "name" in cols:
            campos_base.append("name")
            valores_base.append("Negocio Principal")
        if "nombre" in cols:
            campos_base.append("nombre")
            valores_base.append("Negocio Principal")
        if "tipo" in cols:
            campos_base.append("tipo")
            valores_base.append("general")
        if "whatsapp_number" in cols:
            campos_base.append("whatsapp_number")
            valores_base.append("573229252177")

        placeholders_base = ", ".join(["%s"] * len(campos_base))
        cursor.execute(f"""
            INSERT INTO businesses ({", ".join(campos_base)})
            VALUES ({placeholders_base})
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
        conn.close()


def obtener_numero_disponible():
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT numero
            FROM numeros_twilio
            WHERE en_uso = FALSE
            ORDER BY id ASC
            LIMIT 1
        """)
        resultado = cursor.fetchone()

        if resultado:
            numero = normalizar_numero(resultado[0])
            cursor.execute("""
                UPDATE numeros_twilio
                SET en_uso = TRUE
                WHERE numero = %s
            """, (numero,))
            conn.commit()
            return numero

        cursor.execute("SELECT numero FROM numeros_twilio ORDER BY id ASC LIMIT 1")
        fallback = cursor.fetchone()
        numero_base = normalizar_numero(fallback[0]) if fallback else "573229252177"

        cursor.execute("""
            INSERT INTO numeros_twilio (numero, en_uso)
            VALUES (%s, TRUE)
            ON CONFLICT (numero) DO NOTHING
        """, (numero_base,))
        conn.commit()
        return numero_base
    except Exception as e:
        conn.rollback()
        print(f"⚠️ Aviso en obtener_numero_disponible: {e}")
        return "573229252177"
    finally:
        conn.close()


def crear_negocio(nombre, whatsapp_number):
    whatsapp_number = normalizar_numero(whatsapp_number)
    tipo_inferido = _inferir_tipo_negocio(nombre)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("ALTER TABLE businesses DROP CONSTRAINT IF EXISTS businesses_whatsapp_number_key")
        conn.commit()

        cols = _obtener_columnas_tabla(cursor, "businesses")
        campos = []
        valores = []

        if "name" in cols:
            campos.append("name")
            valores.append(nombre)
        if "nombre" in cols:
            campos.append("nombre")
            valores.append(nombre)
        if "tipo" in cols:
            campos.append("tipo")
            valores.append(tipo_inferido)
        if "whatsapp_number" in cols:
            campos.append("whatsapp_number")
            valores.append(whatsapp_number)

        if not campos:
            campos = ["name", "tipo", "whatsapp_number"]
            valores = [nombre, tipo_inferido, whatsapp_number]

        placeholders = ", ".join(["%s"] * len(campos))
        columnas_sql = ", ".join(campos)

        cursor.execute(f"""
            INSERT INTO businesses ({columnas_sql})
            VALUES ({placeholders})
            RETURNING id
        """, valores)
        biz_id = cursor.fetchone()[0]
        conn.commit()
        return biz_id
    except Exception:
        conn.rollback()
        raise
    finally:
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

        datos = {
            col_u: username,
            col_p: password,
        }
        if "numero_twilio" in cols:
            datos["numero_twilio"] = numero_twilio
        if "numero_cliente" in cols:
            datos["numero_cliente"] = numero_cliente
        if "business_id" in cols:
            datos["business_id"] = business_id

        cursor.execute(f"SELECT 1 FROM cuentas WHERE {col_u} = %s LIMIT 1", (username,))
        existente = cursor.fetchone()

        if existente:
            set_clauses = [f"{k} = %s" for k in datos.keys() if k != col_u]
            valores_upd = [v for k, v in datos.items() if k != col_u] + [username]
            cursor.execute(
                f"UPDATE cuentas SET {', '.join(set_clauses)} WHERE {col_u} = %s",
                valores_upd
            )
        else:
            campos_sql = ", ".join(datos.keys())
            placeholders = ", ".join(["%s"] * len(datos))
            cursor.execute(
                f"INSERT INTO cuentas ({campos_sql}) VALUES ({placeholders})",
                list(datos.values())
            )

        conn.commit()
        return business_id
    except Exception:
        conn.rollback()
        raise
    finally:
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
            WHERE {col_u} = %s AND {col_p} = %s
        """, (username, password))
        return cursor.fetchone()
    finally:
        conn.close()


def guardar_respuesta(tipo, palabra, respuesta, business_id=1):
    tipo = normalizar_numero(tipo)
    palabra = palabra.strip().lower()
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT 1 FROM respuestas
            WHERE palabra = %s AND business_id = %s
            LIMIT 1
        """, (palabra, business_id))
        row = cursor.fetchone()
        if row:
            cursor.execute("""
                UPDATE respuestas
                SET tipo = %s, respuesta = %s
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
                ORDER BY ctid DESC
                LIMIT 1
            """, (palabra, business_id))
            res = cursor.fetchone()
            if res:
                return res[0]
            return None

        cursor.execute("""
            SELECT respuesta FROM respuestas
            WHERE palabra = %s AND (tipo = %s OR tipo LIKE %s)
            ORDER BY ctid DESC
            LIMIT 1
        """, (palabra, tipo, f"%{tipo[-10:]}" if len(tipo) >= 10 else tipo))
        res = cursor.fetchone()
        return res[0] if res else None
    finally:
        conn.close()


def listar_respuestas(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "respuestas")
        col_id = "id" if "id" in cols else "0"
        cursor.execute(f"""
            SELECT {col_id}, palabra, respuesta
            FROM respuestas
            WHERE business_id = %s
            ORDER BY palabra ASC
        """, (business_id,))
        return cursor.fetchall()
    finally:
        conn.close()


def eliminar_respuesta(respuesta_id, business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            DELETE FROM respuestas
            WHERE id = %s AND business_id = %s
        """, (respuesta_id, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def registrar_cliente(numero, negocio, business_id=1, nombre=None, forzar_negocio=False):
    numero = normalizar_numero(numero)
    negocio = normalizar_numero(negocio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "clientes")
        if "negocio" not in cols:
            cursor.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS negocio TEXT")
        if "business_id" not in cols:
            cursor.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS business_id INTEGER")
        if "ultimo_mensaje" not in cols:
            cursor.execute("ALTER TABLE clientes ADD COLUMN IF NOT EXISTS ultimo_mensaje TIMESTAMP DEFAULT CURRENT_TIMESTAMP")

        if forzar_negocio:
            cursor.execute("DELETE FROM clientes WHERE numero = %s", (numero,))
            cursor.execute("""
                INSERT INTO clientes (numero, nombre, negocio, business_id, ultimo_mensaje)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
            """, (numero, nombre, negocio, business_id))
            conn.commit()
            return

        cursor.execute("""
            SELECT 1 FROM clientes
            WHERE numero = %s AND COALESCE(business_id, 1) = %s
            LIMIT 1
        """, (numero, business_id))
        row = cursor.fetchone()
        if row:
            cursor.execute("""
                UPDATE clientes
                SET ultimo_mensaje = CURRENT_TIMESTAMP,
                    negocio = COALESCE(%s, negocio),
                    business_id = COALESCE(business_id, %s),
                    nombre = COALESCE(%s, nombre)
                WHERE numero = %s AND COALESCE(business_id, 1) = %s
            """, (negocio, business_id, nombre, numero, business_id))
        else:
            cursor.execute("""
                INSERT INTO clientes (numero, nombre, negocio, business_id, ultimo_mensaje)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
            """, (numero, nombre, negocio, business_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def obtener_negocio_por_cliente(numero_cliente):
    numero_cliente = normalizar_numero(numero_cliente)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "clientes")
        col_biz = "business_id" if "business_id" in cols else "1"
        col_neg = "negocio" if "negocio" in cols else "NULL"
        col_ord = "ultimo_mensaje" if "ultimo_mensaje" in cols else "ctid"

        cursor.execute(f"""
            SELECT {col_biz}, {col_neg}
            FROM clientes
            WHERE numero = %s
            ORDER BY {col_ord} DESC, ctid DESC
            LIMIT 1
        """, (numero_cliente,))
        return cursor.fetchone()
    finally:
        conn.close()


def listar_clientes(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "clientes")
        col_id = "id" if "id" in cols else "0"
        col_nom = "nombre" if "nombre" in cols else "NULL"
        col_ult = "ultimo_mensaje" if "ultimo_mensaje" in cols else "CURRENT_TIMESTAMP"

        cursor.execute(f"""
            SELECT {col_id}, numero, {col_nom}, {col_ult}
            FROM clientes
            WHERE business_id = %s
            ORDER BY ctid DESC
        """, (business_id,))
        return cursor.fetchall()
    finally:
        conn.close()


def guardar_mensaje(cliente, negocio, mensaje, es_bot=False, business_id=1):
    cliente = normalizar_numero(cliente)
    negocio = normalizar_numero(negocio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "mensajes")
        datos = {"mensaje": mensaje}
        for c in _columnas_contacto_presentes(cols):
            datos[c] = cliente
        if "negocio" in cols:
            datos["negocio"] = negocio
        if "es_bot" in cols:
            datos["es_bot"] = es_bot
        if "business_id" in cols:
            datos["business_id"] = business_id

        campos_sql = ", ".join(datos.keys())
        placeholders = ", ".join(["%s"] * len(datos))
        cursor.execute(f"INSERT INTO mensajes ({campos_sql}) VALUES ({placeholders})", list(datos.values()))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def establecer_estado(cliente, negocio, estado, business_id=1):
    cliente = normalizar_numero(cliente)
    negocio = normalizar_numero(negocio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "estados")
        tiene_biz = "business_id" in cols

        params_sel = []
        cond_c = _condicion_contacto(cols, cliente, params_sel)
        if tiene_biz:
            where_sql = f"{cond_c} AND COALESCE(business_id, 1) = %s"
            params_sel.append(business_id)
        else:
            where_sql = cond_c

        cursor.execute(f"SELECT 1 FROM estados WHERE {where_sql} LIMIT 1", params_sel)
        row = cursor.fetchone()

        if row:
            sets = ["estado = %s"]
            vals = [estado]
            for c in _columnas_contacto_presentes(cols):
                sets.append(f"{c} = %s")
                vals.append(cliente)
            if "negocio" in cols:
                sets.append("negocio = %s")
                vals.append(negocio)
            if tiene_biz:
                sets.append("business_id = COALESCE(business_id, %s)")
                vals.append(business_id)
            if "actualizado" in cols:
                sets.append("actualizado = CURRENT_TIMESTAMP")

            params_upd = []
            cond_upd = _condicion_contacto(cols, cliente, params_upd)
            if tiene_biz:
                where_upd = f"{cond_upd} AND COALESCE(business_id, 1) = %s"
                params_upd.append(business_id)
            else:
                where_upd = cond_upd

            cursor.execute(f"UPDATE estados SET {', '.join(sets)} WHERE {where_upd}", vals + params_upd)
        else:
            datos = {"estado": estado}
            for c in _columnas_contacto_presentes(cols):
                datos[c] = cliente
            if "negocio" in cols:
                datos["negocio"] = negocio
            if tiene_biz:
                datos["business_id"] = business_id

            campos_sql = ", ".join(datos.keys())
            placeholders = ", ".join(["%s"] * len(datos))
            cursor.execute(f"INSERT INTO estados ({campos_sql}) VALUES ({placeholders})", list(datos.values()))

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def obtener_estado(cliente, business_id=1):
    cliente = normalizar_numero(cliente)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "estados")
        params = []
        cond_c = _condicion_contacto(cols, cliente, params)
        if "business_id" in cols:
            where_sql = f"{cond_c} AND COALESCE(business_id, 1) = %s"
            params.append(business_id)
        else:
            where_sql = cond_c

        cursor.execute(f"SELECT estado FROM estados WHERE {where_sql} ORDER BY ctid DESC LIMIT 1", params)
        res = cursor.fetchone()
        return res[0] if res else None
    finally:
        conn.close()


def limpiar_estado(cliente, business_id=1):
    cliente = normalizar_numero(cliente)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "estados")
        params = []
        cond_c = _condicion_contacto(cols, cliente, params)
        if "business_id" in cols:
            where_sql = f"{cond_c} AND COALESCE(business_id, 1) = %s"
            params.append(business_id)
        else:
            where_sql = cond_c

        cursor.execute(f"DELETE FROM estados WHERE {where_sql}", params)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def guardar_cita(cliente, negocio, fecha, business_id=1):
    cliente = normalizar_numero(cliente)
    negocio = normalizar_numero(negocio)
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "citas")
        datos = {"fecha": fecha}
        for c in _columnas_contacto_presentes(cols):
            datos[c] = cliente
        if "negocio" in cols:
            datos["negocio"] = negocio
        if "business_id" in cols:
            datos["business_id"] = business_id

        campos_sql = ", ".join(datos.keys())
        placeholders = ", ".join(["%s"] * len(datos))
        cursor.execute(f"INSERT INTO citas ({campos_sql}) VALUES ({placeholders})", list(datos.values()))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def listar_citas(business_id):
    conn = conectar()
    cursor = conn.cursor()
    try:
        cols = _obtener_columnas_tabla(cursor, "citas")
        col_id = "id" if "id" in cols else "0"
        col_c = _columnas_contacto_presentes(cols)[0]
        col_est = "estado" if "estado" in cols else "'pendiente'"
        col_cre = "creado" if "creado" in cols else "CURRENT_TIMESTAMP"

        cursor.execute(f"""
            SELECT {col_id}, {col_c}, fecha, {col_est}, {col_cre}
            FROM citas
            WHERE business_id = %s
            ORDER BY ctid DESC
        """, (business_id,))
        return cursor.fetchall()
    finally:
        conn.close()
