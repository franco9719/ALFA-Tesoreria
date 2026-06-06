"""Tests mínimos del núcleo financiero (stdlib unittest, sin dependencias).

Monta una BD SQLite temporal con el esquema real (db.init_db) y datos
deterministas, y valida los cálculos críticos: agregación del Forecast, neteo y
detección de transferencias huérfanas, y los KPIs de pareja.

Ejecutar:  .venv/bin/python -m unittest tests.test_finanzas -v
"""
import os
import tempfile
import unittest

from src import db


class NucleoFinancieroTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # BD temporal aislada (no toca data/tesoreria.db).
        fd, cls.tmp_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        cls._orig_path = db.DB_PATH
        db.DB_PATH = cls.tmp_path
        db.init_db()  # esquema real + seeds + migraciones idempotentes

        with db.connect() as c:
            oid = c.execute("SELECT id FROM owners LIMIT 1").fetchone()[0]
            bid = c.execute("SELECT id FROM bancos LIMIT 1").fetchone()[0]
            cls.cuenta = c.execute(
                "INSERT INTO cuentas (alias, owner_id, banco_id, tipo, saldo_inicial, estado) "
                "VALUES ('Test', ?, ?, 'corriente', 0, 'activa')", (oid, bid)
            ).lastrowid

            def tag(code, name, ing, gas, transf=0, parent=None):
                return c.execute(
                    "INSERT INTO tags (code, display_name, color, parent_id, es_ingreso, "
                    "es_gasto, es_transferencia, is_visible) VALUES (?, ?, '#888', ?, ?, ?, ?, 1)",
                    (code, name, parent, ing, gas, transf),
                ).lastrowid

            cls.t_gasto = tag("T_HOGAR", "Hogar", 0, 1)
            cls.t_ing = tag("T_NOMINA", "Nómina", 1, 0)
            cls.t_int_parent = tag("T_INT", "Internas", 0, 0)
            cls.t_transf = tag("T_ENTRE", "Entre cuentas test", 0, 0, transf=1, parent=cls.t_int_parent)

            def tx(fecha, imp, tag_id, subtag=None):
                c.execute(
                    "INSERT INTO transactions (cuenta_id, fecha_operacion, concepto, importe, "
                    "hash_dedup, tag_id, subtag_id, estado_importacion) "
                    "VALUES (?, ?, 'x', ?, ?, ?, ?, 'confirmado')",
                    (cls.cuenta, fecha, imp, f"{fecha}-{imp}-{tag_id}", tag_id, subtag),
                )

            # Enero 2025: ingreso 300, gasto 100, y una transferencia huérfana +50.
            tx("2025-01-05", 300.0, cls.t_ing)
            tx("2025-01-10", -100.0, cls.t_gasto)
            tx("2025-01-15", 50.0, cls.t_int_parent, cls.t_transf)
            c.commit()

    @classmethod
    def tearDownClass(cls):
        db.DB_PATH = cls._orig_path
        try:
            os.unlink(cls.tmp_path)
        except OSError:
            pass

    # ---- Forecast ----
    def test_resumen_totales_mensuales(self):
        from src import forecast as f
        with db.connect() as c:
            d = f.get_resumen_anio(c, 2025)
        self.assertAlmostEqual(d["ingresos"]["totales_mes"][0], 300.0)
        self.assertAlmostEqual(d["gastos"]["totales_mes"][0], 100.0)
        # La transferencia NO contamina ingresos/gastos (se netea aparte).
        self.assertEqual(d["transferencias"]["hay_transferencias"], True)

    # ---- Conciliación / transferencias (sin IDs mágicos) ----
    def test_transfer_target_por_flag(self):
        from src import conciliacion as cc
        with db.connect() as c:
            parent, sub = cc._transfer_target(c)
        self.assertEqual((parent, sub), (self.t_int_parent, self.t_transf))

    def test_neteo_y_huerfano(self):
        from src import conciliacion as cc
        with db.connect() as c:
            neteo = cc.estado_neteo(c, 2025)
            huerfanos = cc.detectar_huerfanos(c, 2025)
        self.assertAlmostEqual(neteo["balance"], 50.0)
        self.assertTrue(neteo["descuadre"])
        self.assertEqual(len(huerfanos), 1)
        self.assertAlmostEqual(huerfanos[0]["importe"], 50.0)

    # ---- KPIs de pareja ----
    def test_panel_pareja(self):
        from src import tesoreria_kpis as k
        with db.connect() as c:
            p = k.panel_pareja(c, 2025)
        self.assertEqual(p["ref_mes"], 1)            # enero, único mes con datos
        self.assertAlmostEqual(p["pct_gastado"], round(100 / 300 * 100, 1))
        self.assertFalse(p["tiene_comparacion"])      # no hay datos de 2024

    def test_saldo_consolidado(self):
        from src import tesoreria_kpis as k
        from src import cuentas as cuentas_mod
        with db.connect() as c:
            cuentas = cuentas_mod.listar_cuentas(c)
            saldo = k.saldo_consolidado(c, cuentas)
        # saldo_inicial(0) + neto(300 - 100 + 50) = 250
        self.assertAlmostEqual(saldo, 250.0)

    def test_serie_real_previsto_shape(self):
        from src import tesoreria_kpis as k
        with db.connect() as c:
            serie = k.serie_real_previsto(c, 2025)
        self.assertEqual(len(serie), 12)
        self.assertAlmostEqual(serie[0]["ingresos"], 300.0)
        self.assertAlmostEqual(serie[0]["gastos"], 100.0)

    # ---- Conciliación de tesorería (regresiones) ----
    def _conciliar(self, cargo):
        """Helper: concilia UN cargo contra los movimientos reales de la cuenta."""
        from src import forecast_drill as fd
        with db.connect() as c:
            fd._conciliar_cargos(c, self.cuenta, [cargo])
        return cargo

    def test_concilia_gasto_desglosado(self):
        """REGRESIÓN: un gasto real DESGLOSADO (split parent) cuyo tag global
        coincide con un concepto programado debe marcarse PAGADO, aunque sus
        hijos tengan otros tags. (Antes el padre se excluía y quedaba pendiente.)"""
        with db.connect() as c:
            parent_id = c.execute(
                "INSERT INTO transactions (cuenta_id, fecha_operacion, concepto, importe, "
                "hash_dedup, tag_id, subtag_id, estado_importacion, tiene_hijos) "
                "VALUES (?, '2025-03-01', 'Adeudo tarjeta', -87.31, 'desg-p', ?, NULL, 'confirmado', 1)",
                (self.cuenta, self.t_gasto)).lastrowid
            for h, imp in (("desg-h1", -57.32), ("desg-h2", -29.99)):
                c.execute(
                    "INSERT INTO transactions (cuenta_id, fecha_operacion, concepto, importe, "
                    "hash_dedup, tag_id, subtag_id, estado_importacion, split_de) "
                    "VALUES (?, '2025-03-01', 'hijo', ?, ?, ?, NULL, 'confirmado', ?)",
                    (self.cuenta, imp, h, self.t_ing, parent_id))
            c.commit()
        try:
            cargo = {"origen": "gasto_programado", "nombre": "Credito", "importe": 87.31,
                     "es_ingreso": False, "tag_id": self.t_gasto, "subtag_id": None,
                     "fecha": "2025-03-01", "margen_tolerancia": 0,
                     "dia_inicio_ventana": None, "dia_fin_ventana": None}
            self._conciliar(cargo)
            self.assertEqual(cargo["estado"], "pagado")          # ← el control clave
            self.assertAlmostEqual(cargo["importe_real"], 87.31)
        finally:
            with db.connect() as c:
                c.execute("DELETE FROM transactions WHERE hash_dedup IN ('desg-p','desg-h1','desg-h2')")
                c.commit()

    def test_concilia_hijo_de_desglose(self):
        """REGRESIÓN: un concepto programado cuyo tag coincide con el de un HIJO de
        un desglose (no con el padre) debe marcarse PAGADO contra ese hijo.
        (Caso 'Bicicleta Canyon': el cargo real es un hijo del adeudo de tarjeta.)"""
        with db.connect() as c:
            parent_id = c.execute(
                "INSERT INTO transactions (cuenta_id, fecha_operacion, concepto, importe, "
                "hash_dedup, tag_id, subtag_id, estado_importacion, tiene_hijos) "
                "VALUES (?, '2025-03-05', 'IMAGIN CREDITO', -500.00, 'imc-p', ?, NULL, 'confirmado', 1)",
                (self.cuenta, self.t_ing)).lastrowid          # padre con OTRO tag
            child_id = c.execute(
                "INSERT INTO transactions (cuenta_id, fecha_operacion, concepto, importe, "
                "hash_dedup, tag_id, subtag_id, estado_importacion, split_de) "
                "VALUES (?, '2025-03-05', 'Canyon', -263.13, 'imc-h', ?, NULL, 'confirmado', ?)",
                (self.cuenta, self.t_gasto, parent_id)).lastrowid
            c.commit()
        try:
            cargo = {"origen": "gasto_programado", "nombre": "Bicicleta Canyon",
                     "importe": 263.13, "es_ingreso": False, "tag_id": self.t_gasto,
                     "subtag_id": None, "fecha": "2025-03-05", "margen_tolerancia": 0,
                     "dia_inicio_ventana": None, "dia_fin_ventana": None}
            self._conciliar(cargo)
            self.assertEqual(cargo["estado"], "pagado")          # ← debe casar con el hijo
            self.assertAlmostEqual(cargo["importe_real"], 263.13)
        finally:
            with db.connect() as c:
                c.execute("DELETE FROM transactions WHERE hash_dedup IN ('imc-p','imc-h')")
                c.commit()

    def test_concilia_con_margen_tolerancia(self):
        """REGRESIÓN: un recibo variable (Wifi 130 €, margen 35 %) debe casar con
        el cobro real aunque difiera (109,38 €). (Antes la tolerancia fija del 2 %
        lo dejaba pendiente.)"""
        with db.connect() as c:
            c.execute(
                "INSERT INTO transactions (cuenta_id, fecha_operacion, concepto, importe, "
                "hash_dedup, tag_id, subtag_id, estado_importacion) "
                "VALUES (?, '2025-03-03', 'Telefonica', -109.38, 'wifi-real', ?, NULL, 'confirmado')",
                (self.cuenta, self.t_gasto))
            c.commit()
        try:
            cargo = {"origen": "gasto_programado", "nombre": "Wifi", "importe": 130.0,
                     "es_ingreso": False, "tag_id": self.t_gasto, "subtag_id": None,
                     "fecha": "2025-03-03", "margen_tolerancia": 35,
                     "dia_inicio_ventana": None, "dia_fin_ventana": None}
            self._conciliar(cargo)
            self.assertEqual(cargo["estado"], "pagado")
            self.assertAlmostEqual(cargo["importe_real"], 109.38)
            # Y SIN margen (0 %), ese mismo recibo NO debe casar (queda pendiente).
            cargo2 = dict(cargo); cargo2["margen_tolerancia"] = 0
            self._conciliar(cargo2)
            self.assertEqual(cargo2["estado"], "pendiente")
        finally:
            with db.connect() as c:
                c.execute("DELETE FROM transactions WHERE hash_dedup = 'wifi-real'")
                c.commit()

    def test_concilia_ventana_flexible_mismo_mes(self):
        """REGRESIÓN cross-month: con ventana flexible [día 1, día 10] (di<=df), un
        cargo esperado el día 3 debe casar con el cobro real del día 4 del MISMO
        mes — sin que la ventana se ancle por error al mes anterior."""
        with db.connect() as c:
            c.execute(
                "INSERT INTO transactions (cuenta_id, fecha_operacion, concepto, importe, "
                "hash_dedup, tag_id, subtag_id, estado_importacion) "
                "VALUES (?, '2025-03-04', 'Recibo X', -50.00, 'vf-real', ?, NULL, 'confirmado')",
                (self.cuenta, self.t_gasto))
            c.commit()
        try:
            cargo = {"origen": "gasto_programado", "nombre": "Recibo X", "importe": 50.0,
                     "es_ingreso": False, "tag_id": self.t_gasto, "subtag_id": None,
                     "fecha": "2025-03-03", "margen_tolerancia": 0,
                     "dia_inicio_ventana": 1, "dia_fin_ventana": 10}
            self._conciliar(cargo)
            self.assertEqual(cargo["estado"], "pagado")
            self.assertAlmostEqual(cargo["importe_real"], 50.0)
        finally:
            with db.connect() as c:
                c.execute("DELETE FROM transactions WHERE hash_dedup = 'vf-real'")
                c.commit()

    def test_reverso_pago_deuda(self):
        """Reverso automático: si a un movimiento que alimentó una deuda se le
        quita el tag, el pago 'auto' se deshace (borra deuda_pagos y descuenta
        amortizado_actual)."""
        from src import deudas as deudas_mod
        with db.connect() as c:
            did = c.execute(
                "INSERT INTO deudas (nombre_deuda, importe_total_deuda, cuota_mensual, "
                "estado, cuenta_corriente_id, tag_id) "
                "VALUES ('Prestamo X', 1000, 50, 'activa', ?, ?)",
                (self.cuenta, self.t_gasto)).lastrowid
            tx = c.execute(
                "INSERT INTO transactions (cuenta_id, fecha_operacion, concepto, importe, "
                "hash_dedup, tag_id, subtag_id, estado_importacion) "
                "VALUES (?, '2025-04-05', 'Cuota', -50.00, 'deuda-rev', ?, NULL, 'confirmado')",
                (self.cuenta, self.t_gasto)).lastrowid
            c.commit()
        try:
            with db.connect() as c:
                res = deudas_mod.conciliar_pago_si_coincide(c, tx)
                self.assertTrue(res and res["aplicado"])
                amort = c.execute("SELECT amortizado_actual FROM deudas WHERE id=?", (did,)).fetchone()[0]
                self.assertAlmostEqual(amort, 50.0)
                self.assertEqual(c.execute(
                    "SELECT COUNT(*) FROM deuda_pagos WHERE transaction_id=?", (tx,)).fetchone()[0], 1)
            # Se le quita el tag → debe revertirse el pago.
            with db.connect() as c:
                c.execute("UPDATE transactions SET tag_id = NULL WHERE id = ?", (tx,))
                c.commit()
                rev = deudas_mod.revertir_pago_si_existe(c, tx)
                self.assertTrue(rev and rev["revertido"])
                amort2 = c.execute("SELECT amortizado_actual FROM deudas WHERE id=?", (did,)).fetchone()[0]
                self.assertAlmostEqual(amort2, 0.0)
                self.assertEqual(c.execute(
                    "SELECT COUNT(*) FROM deuda_pagos WHERE transaction_id=?", (tx,)).fetchone()[0], 0)
        finally:
            with db.connect() as c:
                c.execute("DELETE FROM deuda_pagos WHERE transaction_id = ?", (tx,))
                c.execute("DELETE FROM transactions WHERE hash_dedup = 'deuda-rev'")
                c.execute("DELETE FROM deudas WHERE id = ?", (did,))
                c.commit()

    # ---- Margen de Disfrute (Pocket Money) ----
    def test_margen_dos_bandas_y_bolsa(self):
        """El Pocket se reparte SOLO entre Alba y Franco (sin banda Conjunto), el
        reparto por banda suma el margen mensual, y el 'baño de realidad' cuadra:
        bolsa_total_anual − ocio_gozado_anio = bolsa_restante_real."""
        from src import pocket
        with db.connect() as c:
            cfg = pocket.set_config(c, objetivo_fin_anio=0.0, pct_alba=50.0, pct_franco=50.0)
            m = pocket.margen_disfrute(c, 2025, 1)
        # Config estrictamente a dos bandas.
        self.assertEqual(set(cfg["pct"].keys()), {"alba", "franco"})
        self.assertAlmostEqual(cfg["frac"]["alba"] + cfg["frac"]["franco"], 1.0)
        # La salida ya no tiene banda 'conjunto'.
        self.assertNotIn("margen_conjunto", m)
        self.assertIn("margen_alba", m)
        self.assertIn("margen_franco", m)
        # El reparto por bandas suma el margen mensual.
        self.assertAlmostEqual(m["margen_alba"] + m["margen_franco"], m["margen_mensual"])
        # Baño de realidad coherente.
        self.assertAlmostEqual(round(m["bolsa_total_anual"] - m["ocio_gozado_anio"], 2),
                               m["bolsa_restante_real"])
        # Campos del rastreador de consecuencias presentes.
        for k in ("meses_futuros", "nuevo_margen_futuro_alba",
                  "nuevo_margen_futuro_franco", "excedido_alba", "excedido_franco"):
            self.assertIn(k, m)

    def test_margen_ocio_no_programado_cuenta_integro(self):
        """REGRESIÓN: el ocio espontáneo (ni gasto programado ni deuda) descuenta
        del margen de disfrute por COMPLETO, aunque quepa en el presupuesto manual.
        Solo la parte comprometida (GP/deuda) queda protegida.

        Caso: real 80 € de ocio · presupuesto MANUAL 1000 € · GP comprometido 50 €.
        Antes (escudo = presupuesto): consumo 0 €. Ahora (escudo = solo GP/deuda):
        consumo 30 € (= 80 − 50)."""
        from src import pocket
        with db.connect() as c:
            ocio = c.execute(
                "INSERT INTO tags (code, display_name, color, parent_id, es_ingreso, "
                "es_gasto, es_transferencia, is_visible) "
                "VALUES ('T_OCIO', 'Ocio test', '#888', NULL, 0, 1, 0, 1)"
            ).lastrowid
            # Este tag cuenta como ocio de la banda 'franco'.
            c.execute("INSERT INTO pocket_ocio_tags (tag_id, bucket) VALUES (?, 'franco')", (ocio,))
            # Comprometido: un gasto programado de 50 €/mes sobre ese tag.
            c.execute(
                "INSERT INTO gastos_programados (nombre, tag_id, subtag_id, importe, "
                "fecha_inicio, es_ingreso, activo, frecuencia) "
                "VALUES ('Cuota ocio', ?, NULL, 50.0, '2025-01-01', 0, 1, 'mensual')",
                (ocio,))
            c.commit()
        try:
            mi = 2  # marzo (índice 0-based)
            real = [0.0] * 12; real[mi] = 80.0
            budget = [0.0] * 12; budget[mi] = 1000.0   # presupuesto MANUAL alto
            data = {"gastos": {"rows": [{
                "tag_id": ocio, "is_subtag": False, "parent_id": None,
                "monthly_real": real, "monthly_budget": budget,
            }]}}
            with db.connect() as c:
                over, real_cubo = pocket._consumo_no_presupuestado(c, 2025, 3, data)
            self.assertAlmostEqual(over["franco"], 30.0)        # ← el control clave
            self.assertAlmostEqual(real_cubo["franco"], 80.0)
        finally:
            with db.connect() as c:
                c.execute("DELETE FROM pocket_ocio_tags WHERE tag_id = ?", (ocio,))
                c.execute("DELETE FROM gastos_programados WHERE tag_id = ?", (ocio,))
                c.execute("DELETE FROM tags WHERE id = ?", (ocio,))
                c.commit()


if __name__ == "__main__":
    unittest.main(verbosity=2)
