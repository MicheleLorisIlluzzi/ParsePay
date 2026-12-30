import argparse
import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
import random
import sys
from pathlib import Path
from typing import Optional

# Permette di lanciare lo script da qualsiasi directory (`python scripts/seed.py`)
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.database import SessionLocal, init_db
from backend.models import Budget, Contact, Split, SplitStatus, Transaction, User
from backend.repository import DatabaseRepository

TWO_PLACES = Decimal("0.01")


def _to_cents(amount: Decimal) -> int:
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _from_cents(cents: int) -> Decimal:
    return (Decimal(cents) / Decimal(100)).quantize(TWO_PLACES)


def _rand_eur(rng: random.Random, low: float, high: float) -> str:
    val = Decimal(str(round(rng.uniform(low, high), 2))).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    return str(val)


def seed_database(accept_tos: bool = False) -> None:
    init_db()
    db = SessionLocal()
    try:
        repo = DatabaseRepository(db)

        # Pulisce l'eventuale utente demo precedente (cascade elimina spese, quote, contatti, budget)
        existing = repo.get_user_by_email("demo@parsepay.local")
        if existing is not None:
            db.delete(existing)
            db.commit()

        user = User(email="demo@parsepay.local")
        if accept_tos:
            user.accept_tos()
        db.add(user)
        db.commit()
        db.refresh(user)

        # ======================================================================
        # 1. Rubrica contatti ricca (30 contatti: famiglia, relazioni, città, omonimi)
        # ======================================================================
        # Genitori
        mamma = repo.create_contact(user.id, "Maria Esposito", alias="mamma")
        papa = repo.create_contact(user.id, "Giuseppe Esposito", alias="papà")

        # Fratelli & sorelle (anche acquisiti)
        carlo = repo.create_contact(user.id, "Carlo Esposito", alias="fratello")
        chiara = repo.create_contact(user.id, "Chiara Esposito", alias="sorella")
        davide = repo.create_contact(user.id, "Davide Conti", alias="fratellastro")
        elena = repo.create_contact(user.id, "Elena Conti", alias="sorellastra")

        # Famiglia allargata
        nonno = repo.create_contact(user.id, "Antonio Esposito", alias="nonno")
        nonna = repo.create_contact(user.id, "Rosa Greco", alias="nonna")
        zio = repo.create_contact(user.id, "Massimo Esposito", alias="zio")
        zia = repo.create_contact(user.id, "Patrizia Rinaldi", alias="zia")
        cugino = repo.create_contact(user.id, "Federico Esposito", alias="cugino")

        # Relazioni sentimentali
        sofia = repo.create_contact(user.id, "Sofia Marchetti", alias="fidanzata")
        valentina = repo.create_contact(user.id, "Valentina Serra", alias="ex fidanzata")

        # Coinquilini divisi per città
        loris = repo.create_contact(user.id, "Loris De Luca", alias="coinquilino foggia")
        vincenzo = repo.create_contact(user.id, "Vincenzo Rizzo", alias="coinquilino foggia")
        andrea = repo.create_contact(user.id, "Andrea Pellegrini", alias="coinquilino bari")
        simone = repo.create_contact(user.id, "Simone Gallo", alias="coinquilino bari")

        # Casa / Affitto
        roberto = repo.create_contact(user.id, "Roberto Ferri", alias="padrone di casa")
        francesca = repo.create_contact(user.id, "Francesca Moretti", alias="affittuaria")
        nicola = repo.create_contact(user.id, "Nicola Vitale", alias="affittuario")

        # Amici & Migliori amici (con omonimi intenzionali: due Marco e due Luca)
        marco_r = repo.create_contact(user.id, "Marco Rossi", alias="migliore amico")
        marco_b = repo.create_contact(user.id, "Marco Bianchi", alias="amico")
        giulia = repo.create_contact(user.id, "Giulia Lombardi", alias="migliore amica")
        luca_v = repo.create_contact(user.id, "Luca Verdi", alias="amico")
        luca_r = repo.create_contact(user.id, "Luca Romano", alias="compagno di università")
        alessia = repo.create_contact(user.id, "Alessia Fontana", alias="amica")

        # Università, lavoro e sport
        matteo = repo.create_contact(user.id, "Matteo Ricci", alias="compagno di università")
        sara = repo.create_contact(user.id, "Sara Neri", alias="collega")
        daniele = repo.create_contact(user.id, "Daniele Barbieri", alias="collega")
        tommaso = repo.create_contact(user.id, "Tommaso Leone", alias="compagno di calcetto")

        all_contacts = [
            mamma, papa, carlo, chiara, davide, elena,
            nonno, nonna, zio, zia, cugino,
            sofia, valentina,
            loris, vincenzo, andrea, simone,
            roberto, francesca, nicola,
            marco_r, marco_b, giulia, luca_v, luca_r, alessia,
            matteo, sara, daniele, tommaso,
        ]

        # ======================================================================
        # Helper date e creazione transazioni contabilmente esatte
        # ======================================================================
        today = dt.date.today()

        def month_day(day: int) -> dt.date:
            """Data valida nel mese corrente <= oggi."""
            return dt.date(today.year, today.month, max(1, min(day, today.day)))

        def past_month_day(months_ago: int, day: int) -> dt.date:
            """Data valida di N mesi fa (sicura anche a cavallo d'anno e per febbraio)."""
            total_months = today.year * 12 + (today.month - 1) - months_ago
            year = total_months // 12
            month = (total_months % 12) + 1
            return dt.date(year, month, max(1, min(day, 28)))

        transactions_data: list[Transaction] = []

        def add_personal(
            amount: str,
            tx_date: dt.date,
            category: str,
            description: str,
        ) -> None:
            transactions_data.append(
                Transaction(
                    user_id=user.id,
                    total_amount=Decimal(amount).quantize(TWO_PLACES),
                    date=tx_date,
                    category=category,
                    description=description,
                    payer_id=user.id,
                )
            )

        def add_equal_shared(
            amount: str,
            tx_date: dt.date,
            category: str,
            description: str,
            participants: list[Optional[Contact]],
            payer: Optional[Contact] = None,
            settled_contacts: Optional[list[Optional[Contact]]] = None,
            all_settled: bool = False,
            occasional_names: Optional[list[tuple[str, SplitStatus]]] = None,
        ) -> None:
            total_dec = Decimal(amount).quantize(TWO_PLACES)
            settled_set = {
                (None if c is None else c.uuid) for c in (settled_contacts or [])
            }
            payer_key = None if payer is None else payer.uuid

            entries: list[tuple[Optional[str], str, Optional[SplitStatus]]] = []
            for p in participants:
                if p is None:
                    entries.append((None, "Tu", None))
                else:
                    entries.append((p.uuid, p.display_name, None))
            for occ_name, occ_status in (occasional_names or []):
                entries.append((None, occ_name, occ_status))

            total_cents = _to_cents(total_dec)
            base_cents, rem_cents = divmod(total_cents, len(entries))

            payer_idx = 0
            for idx, (c_uuid, name, _) in enumerate(entries):
                is_payer = (c_uuid is None and name == "Tu") if payer_key is None else (c_uuid == payer_key)
                if is_payer:
                    payer_idx = idx
                    break

            splits: list[Split] = []
            for idx, (c_uuid, name, forced_status) in enumerate(entries):
                cents = base_cents + (rem_cents if idx == payer_idx else 0)
                if forced_status is not None:
                    status = forced_status
                elif all_settled or idx == payer_idx:
                    status = SplitStatus.SETTLED
                elif (c_uuid is None and name == "Tu" and None in settled_set) or (
                    c_uuid is not None and c_uuid in settled_set
                ):
                    status = SplitStatus.SETTLED
                else:
                    status = SplitStatus.PENDING

                splits.append(
                    Split(
                        contact_uuid=c_uuid,
                        participant_name=name,
                        share_amount=_from_cents(cents),
                        status=status,
                    )
                )

            transactions_data.append(
                Transaction(
                    user_id=user.id,
                    total_amount=total_dec,
                    date=tx_date,
                    category=category,
                    description=description,
                    payer_id=user.id if payer is None else payer.uuid,
                    splits=splits,
                )
            )

        def add_custom_shared(
            amount: str,
            tx_date: dt.date,
            category: str,
            description: str,
            custom_rows: list[tuple[Optional[Contact], str, SplitStatus]],
            payer: Optional[Contact] = None,
        ) -> None:
            total_dec = Decimal(amount).quantize(TWO_PLACES)
            splits: list[Split] = []
            check_sum = Decimal("0.00")
            for contact, share_str, status in custom_rows:
                share_dec = Decimal(share_str).quantize(TWO_PLACES)
                check_sum += share_dec
                splits.append(
                    Split(
                        contact_uuid=None if contact is None else contact.uuid,
                        participant_name="Tu" if contact is None else contact.display_name,
                        share_amount=share_dec,
                        status=status,
                    )
                )
            assert check_sum == total_dec, f"Somma quote {check_sum} != totale {total_dec} per '{description}'"
            transactions_data.append(
                Transaction(
                    user_id=user.id,
                    total_amount=total_dec,
                    date=tx_date,
                    category=category,
                    description=description,
                    payer_id=user.id if payer is None else payer.uuid,
                    splits=splits,
                )
            )

        # ======================================================================
        # 2. MESE CORRENTE — 38 spese curate (saldi incrociati, omonimi, alert, outlier)
        # ======================================================================
        # --- Abbonamenti (4 spese -> 36,96 € su limite 30,00 € -> EXCEEDED) ---
        add_equal_shared(
            "15.99", month_day(2), "Abbonamenti", "Spotify Family con Marco e Giulia",
            participants=[None, marco_r, giulia],
            payer=None,
            settled_contacts=[marco_r],  # Giulia PENDING (+5,33 €)
        )
        add_personal("12.99", month_day(4), "Abbonamenti", "Abbonamento Netflix")
        add_personal("2.99", month_day(7), "Abbonamenti", "Archiviazione iCloud+")
        add_personal("4.99", month_day(11), "Abbonamenti", "Amazon Prime mensile")

        # --- Ristoranti (7 spese -> 388,50 € su limite 260,00 € -> EXCEEDED + outlier 165 €) ---
        add_personal("18.50", month_day(3), "Ristoranti", "Pranzo veloce in centro")
        add_equal_shared(
            "22.00", month_day(6), "Ristoranti", "Panino gourmet con Luca",
            participants=[None, luca_v],
            payer=None,  # Luca Verdi PENDING (+11,00 €)
        )
        add_equal_shared(
            "68.00", month_day(10), "Ristoranti", "Pizzeria del venerdì con gli amici",
            participants=[None, marco_r, marco_b, luca_v],
            payer=None,  # Tutti PENDING (+17,00 € ciascuno)
        )
        add_custom_shared(
            "54.00", month_day(14), "Ristoranti", "Cena romantica con Sofia",
            custom_rows=[
                (None, "34.00", SplitStatus.SETTLED),
                (sofia, "20.00", SplitStatus.PENDING),  # Sofia PENDING (+20,00 €)
            ],
            payer=None,
        )
        add_equal_shared(
            "45.00", month_day(18), "Ristoranti", "Cena a Bari con coinquilini",
            participants=[andrea, simone, None],
            payer=andrea,  # Tu devi 15,00 € ad Andrea Pellegrini
        )
        add_equal_shared(
            "16.00", month_day(21), "Ristoranti", "Colazione e brunch con Alessia",
            participants=[None, alessia],
            payer=None,
            all_settled=True,
        )
        add_personal("165.00", month_day(23), "Ristoranti", "Cena di laurea straordinaria")

        # --- Alimentari (8 spese -> 266,50 € su limite 270,00 € -> WARNING proiezione) ---
        add_personal("44.50", month_day(2), "Alimentari", "Spesa settimanale supermercato")
        add_equal_shared(
            "66.00", month_day(5), "Alimentari", "Spesa Conad casa Foggia",
            participants=[None, loris, vincenzo],
            payer=None,
            settled_contacts=[vincenzo],  # Loris PENDING (+22,00 €)
        )
        add_personal("24.00", month_day(9), "Alimentari", "Frutta e verdura al mercato")
        add_personal("38.50", month_day(13), "Alimentari", "Spesa Lidl settimanale")
        add_personal("29.80", month_day(17), "Alimentari", "Spesa Eurospin dispensa")
        add_personal("16.20", month_day(20), "Alimentari", "Panificio, latte e salumeria")
        add_equal_shared(
            "28.00", month_day(24), "Alimentari", "Spesa cena in casa con Sofia",
            participants=[None, sofia],
            payer=None,
            all_settled=True,
        )
        add_personal("19.50", month_day(27), "Alimentari", "Spesa veloce fine mese")

        # --- Svago (5 spese -> 118,50 € su limite 120,00 € -> WARNING proiezione) ---
        add_equal_shared(
            "22.00", month_day(8), "Svago", "Cinema serale con Giulia",
            participants=[None, giulia],
            payer=None,  # Giulia PENDING (+11,00 €)
        )
        add_equal_shared(
            "36.00", month_day(12), "Svago", "Bowling con fratelli",
            participants=[None, carlo, chiara, davide],
            payer=None,
            settled_contacts=[carlo],  # Chiara e Davide PENDING (+9,00 € ciascuno)
        )
        add_equal_shared(
            "20.00", month_day(16), "Svago", "Campo da calcetto con Tommaso",
            participants=[None, tommaso],
            payer=None,  # Tommaso PENDING (+10,00 €)
        )
        add_equal_shared(
            "24.00", month_day(22), "Svago", "Birreria e freccette con amici",
            participants=[None, marco_b, luca_v],
            payer=None,
            settled_contacts=[luca_v],  # Marco Bianchi PENDING (+8,00 €)
        )
        add_personal("16.50", month_day(26), "Svago", "Biglietto mostra fotografica")

        # --- Casa e Bollette (4 spese -> 194,50 € su limite 280,00 € -> OK) ---
        add_equal_shared(
            "96.00", month_day(6), "Casa e Bollette", "Bolletta luce casa Foggia",
            participants=[None, loris, vincenzo],
            payer=None,  # Loris e Vincenzo PENDING (+32,00 € ciascuno)
        )
        add_personal("29.90", month_day(10), "Casa e Bollette", "Internet fibra casa")
        add_personal("18.60", month_day(15), "Casa e Bollette", "Detersivi e prodotti casa")
        add_equal_shared(
            "50.00", month_day(19), "Casa e Bollette", "Manutenzione caldaia con padrone di casa",
            participants=[None, roberto],
            payer=None,
            all_settled=True,
        )

        # --- Trasporti (4 spese -> 111,30 € su limite 160,00 € -> OK) ---
        add_personal("35.00", month_day(1), "Trasporti", "Abbonamento autobus mensile")
        add_equal_shared(
            "44.00", month_day(17), "Trasporti", "Benzina viaggio con Marco Rossi",
            participants=[marco_r, None],
            payer=marco_r,  # Tu devi 22,00 € a Marco Rossi (crea saldo incrociato!)
        )
        add_personal("19.80", month_day(21), "Trasporti", "Treno regionale Foggia-Bari A/R")
        add_personal("12.50", month_day(25), "Trasporti", "Parcheggio centro e bus urbano")

        # --- Shopping (2 spese -> 129,00 € su limite 200,00 € -> OK) ---
        add_equal_shared(
            "84.00", month_day(20), "Shopping", "Regali festivi con mamma e papà",
            participants=[None, mamma, papa],
            payer=None,
            all_settled=True,
        )
        add_personal("45.00", month_day(24), "Shopping", "Felpa invernale e guanti")

        # --- Salute, Istruzione, Altro (4 spese) ---
        add_personal("26.50", month_day(11), "Salute", "Farmacia e integratori")
        add_equal_shared(
            "30.00", month_day(15), "Istruzione", "Dispense e fotocopie università",
            participants=[None, luca_r, matteo],
            payer=None,
            settled_contacts=[matteo],  # Luca Romano PENDING (+10,00 €) -> omonimo Luca aperto!
        )
        add_equal_shared(
            "18.00", month_day(23), "Altro", "Birre post-calcetto con Paolo",
            participants=[None],
            payer=None,
            occasional_names=[("Paolo", SplitStatus.PENDING)],  # Occasionale non in rubrica
        )
        add_equal_shared(
            "24.00", month_day(28), "Altro", "Caffè e pausa lavoro con colleghi",
            participants=[None, sara, daniele],
            payer=None,
            settled_contacts=[sara],  # Daniele PENDING (+8,00 €)
        )

        # ======================================================================
        # 3. MESI PRECEDENTI (7 mesi × 34 spese = 238 spese -> 276 totali su 8 mesi)
        # ======================================================================
        for m in range(1, 8):
            rng = random.Random(202600 + m)
            # Fattori stagionali (m=4 ~ Agosto vacanze; m=3 ~ Settembre uni; m=1 ~ Novembre Black Friday)
            is_summer = m in (4, 5)
            is_back_to_uni = m == 3
            is_black_friday = m == 1

            # --- Abbonamenti (4 spese fisse) ---
            add_equal_shared(
                "15.99", past_month_day(m, 2), "Abbonamenti", "Spotify Family con Marco e Giulia",
                participants=[None, marco_r, giulia],
                payer=None,
                all_settled=True,
            )
            add_personal("12.99", past_month_day(m, 4), "Abbonamenti", "Abbonamento Netflix")
            add_personal("2.99", past_month_day(m, 7), "Abbonamenti", "Archiviazione iCloud+")
            add_personal("4.99", past_month_day(m, 11), "Abbonamenti", "Amazon Prime mensile")

            # --- Casa e Bollette (4 spese) ---
            add_personal("29.90", past_month_day(m, 5), "Casa e Bollette", "Internet fibra casa")
            add_equal_shared(
                _rand_eur(rng, 78, 108),
                past_month_day(m, 9),
                "Casa e Bollette",
                "Bolletta luce e gas casa Foggia",
                participants=[None, loris, vincenzo],
                payer=None,
                settled_contacts=[vincenzo] if m == 1 else None,
                all_settled=(m != 1),  # Mese scorso: Loris resta PENDING per test FIFO multi-mese
            )
            add_personal(_rand_eur(rng, 14, 26), past_month_day(m, 16), "Casa e Bollette", "Detersivi, carta e prodotti casa")
            if m == 3:
                add_equal_shared(
                    "60.00", past_month_day(m, 24), "Casa e Bollette", "Riparazione lavatrice con affittuari",
                    participants=[None, francesca, nicola],
                    payer=None,
                    settled_contacts=[francesca],  # Nicola resta PENDING (+20,00 €)
                )
            else:
                add_equal_shared(
                    _rand_eur(rng, 36, 54),
                    past_month_day(m, 22),
                    "Casa e Bollette",
                    "Spese condominiali e pulizia scala con affittuari",
                    participants=[None, francesca, nicola],
                    payer=None,
                    all_settled=True,
                )

            # --- Trasporti (4 spese) ---
            add_personal("35.00", past_month_day(m, 1), "Trasporti", "Abbonamento autobus mensile")
            add_personal(
                _rand_eur(rng, 16, 24),
                past_month_day(m, 10),
                "Trasporti",
                "Treno regionale Foggia-Bari A/R",
            )
            if is_summer:
                add_equal_shared(
                    _rand_eur(rng, 58, 86),
                    past_month_day(m, 15),
                    "Trasporti",
                    "Benzina e pedaggi gita al mare",
                    participants=[None, marco_r, giulia, sofia],
                    payer=None,
                    all_settled=True,
                )
            else:
                add_equal_shared(
                    _rand_eur(rng, 28, 46),
                    past_month_day(m, 14),
                    "Trasporti",
                    "Benzina trasferta con Carlo",
                    participants=[None, carlo],
                    payer=None,
                    all_settled=True,
                )
            add_personal(_rand_eur(rng, 7, 16), past_month_day(m, 23), "Trasporti", "Parcheggi e trasporto urbano")

            # --- Alimentari (8 spese) ---
            add_personal(_rand_eur(rng, 34, 49), past_month_day(m, 3), "Alimentari", "Spesa settimanale supermercato")
            add_equal_shared(
                _rand_eur(rng, 54, 72),
                past_month_day(m, 6),
                "Alimentari",
                "Spesa Conad casa Foggia",
                participants=[None, loris, vincenzo],
                payer=None,
                all_settled=True,
            )
            add_personal(_rand_eur(rng, 18, 28), past_month_day(m, 9), "Alimentari", "Frutta e verdura al mercato")
            add_personal(_rand_eur(rng, 28, 42), past_month_day(m, 13), "Alimentari", "Spesa Lidl settimanale")
            add_equal_shared(
                _rand_eur(rng, 36, 51),
                past_month_day(m, 17),
                "Alimentari",
                "Spesa casa Bari con coinquilini",
                participants=[None, andrea, simone],
                payer=None,
                settled_contacts=[andrea] if m == 1 else None,
                all_settled=(m != 1),  # Mese scorso: Simone resta PENDING
            )
            add_personal(_rand_eur(rng, 12, 22), past_month_day(m, 20), "Alimentari", "Panificio e macelleria")
            add_equal_shared(
                _rand_eur(rng, 30, 46),
                past_month_day(m, 24),
                "Alimentari",
                "Spesa weekend con Sofia",
                participants=[sofia, None],
                payer=sofia,
                all_settled=True,
            )
            add_personal(_rand_eur(rng, 22, 34), past_month_day(m, 27), "Alimentari", "Spesa Eurospin fine mese")

            # --- Ristoranti (6 spese) ---
            if m == 1:
                # Piccolo debito del mese scorso verso Marco Rossi -> testa FIFO multi-mese!
                add_equal_shared(
                    "12.00", past_month_day(1, 12), "Ristoranti", "Colazione bar con Marco Rossi",
                    participants=[marco_r, None],
                    payer=marco_r,
                    all_settled=False,
                )
            else:
                add_equal_shared(
                    _rand_eur(rng, 10, 16),
                    past_month_day(m, 5),
                    "Ristoranti",
                    "Colazione e caffè con colleghi",
                    participants=[None, sara, daniele],
                    payer=None,
                    all_settled=True,
                )

            add_equal_shared(
                _rand_eur(rng, 21, 33),
                past_month_day(m, 8),
                "Ristoranti",
                "Pranzo mensa università con Matteo e Luca",
                participants=[None, matteo, luca_r],
                payer=None,
                all_settled=True,
            )
            add_equal_shared(
                _rand_eur(rng, 52, 76),
                past_month_day(m, 14),
                "Ristoranti",
                "Pizzeria del sabato con gli amici",
                participants=[None, marco_r, marco_b, luca_v, alessia],
                payer=None,
                all_settled=True,
            )
            add_equal_shared(
                _rand_eur(rng, 22, 34),
                past_month_day(m, 18),
                "Ristoranti",
                "Aperitivo in centro con Giulia",
                participants=[None, giulia],
                payer=None,
                all_settled=True,
            )

            # Cena familiare a rotazione (genitori / nonni e zii / fratelli tutti)
            if m % 3 == 0:
                add_equal_shared(
                    _rand_eur(rng, 54, 78),
                    past_month_day(m, 21),
                    "Ristoranti",
                    "Pranzo della domenica con nonni, zii e cugino",
                    participants=[None, nonno, nonna, zio, zia, cugino],
                    payer=None,
                    all_settled=True,
                )
            elif m % 3 == 1:
                add_equal_shared(
                    _rand_eur(rng, 48, 69),
                    past_month_day(m, 21),
                    "Ristoranti",
                    "Cena in trattoria con mamma e papà",
                    participants=[None, mamma, papa],
                    payer=None,
                    all_settled=True,
                )
            else:
                add_equal_shared(
                    _rand_eur(rng, 55, 80),
                    past_month_day(m, 21),
                    "Ristoranti",
                    "Cena in pizzeria con fratelli e sorelle",
                    participants=[None, carlo, chiara, davide, elena],
                    payer=None,
                    all_settled=True,
                )

            # Nei mesi più lontani (5-7) compare una vecchia uscita saldata con ex fidanzata; nei più recenti con Sofia
            if m >= 5:
                add_equal_shared(
                    _rand_eur(rng, 32, 48),
                    past_month_day(m, 25),
                    "Ristoranti",
                    "Apericena con Valentina (vecchio conto)",
                    participants=[None, valentina],
                    payer=None,
                    all_settled=True,
                )
            else:
                add_equal_shared(
                    _rand_eur(rng, 46, 72) if is_summer else _rand_eur(rng, 38, 58),
                    past_month_day(m, 25),
                    "Ristoranti",
                    "Cena fuori con Sofia",
                    participants=[None, sofia],
                    payer=None,
                    all_settled=True,
                )

            # --- Svago (3 spese) ---
            add_equal_shared(
                "20.00", past_month_day(m, 11), "Svago", "Partita di calcetto con Tommaso",
                participants=[None, tommaso],
                payer=None,
                all_settled=True,
            )
            add_equal_shared(
                _rand_eur(rng, 28, 44),
                past_month_day(m, 19),
                "Svago",
                "Cinema e pub con amici",
                participants=[None, marco_r, giulia],
                payer=None,
                all_settled=True,
            )
            if is_summer:
                add_personal(_rand_eur(rng, 75, 125), past_month_day(m, 26), "Svago", "Lido, festival estivo ed escursioni")
            else:
                add_equal_shared(
                    _rand_eur(rng, 30, 48),
                    past_month_day(m, 26),
                    "Svago",
                    "Bowling e serata giochi con fratelli",
                    participants=[None, carlo, chiara, elena],
                    payer=None,
                    all_settled=True,
                )

            # --- Shopping (2 spese) ---
            if is_black_friday:
                add_personal("139.00", past_month_day(m, 24), "Shopping", "Cuffie wireless e giacca Black Friday")
                add_personal("42.00", past_month_day(m, 13), "Shopping", "Accessori scrivania e zaini")
            elif m == 2:
                add_equal_shared(
                    "90.00", past_month_day(m, 15), "Shopping", "Regalo compleanno mamma con fratelli",
                    participants=[chiara, None, carlo, davide, elena],
                    payer=chiara,
                    all_settled=True,
                )
                add_personal("36.50", past_month_day(m, 22), "Shopping", "Magliette e calze")
            else:
                add_personal(_rand_eur(rng, 28, 59), past_month_day(m, 12), "Shopping", "Abbigliamento e scarpe")
                add_personal(_rand_eur(rng, 18, 36), past_month_day(m, 23), "Shopping", "Acquisti vari online")

            # --- Salute (1 spesa) ---
            add_personal(
                _rand_eur(rng, 45, 72) if m == 5 else _rand_eur(rng, 14, 32),
                past_month_day(m, 15),
                "Salute",
                "Dentista controllo periodico" if m == 5 else "Farmacia, integratori e ticket",
            )

            # --- Istruzione (1 spesa) ---
            add_personal(
                _rand_eur(rng, 95, 130) if is_back_to_uni else _rand_eur(rng, 18, 42),
                past_month_day(m, 13),
                "Istruzione",
                "Manuali universitari nuovo semestre" if is_back_to_uni else "Dispense, libri e cancelleria",
            )

            # --- Altro (1 spesa) ---
            add_personal(_rand_eur(rng, 16, 28), past_month_day(m, 28), "Altro", "Barbiere e piccole spese personali")

        for tx in transactions_data:
            tx.confirm()
            db.add(tx)

        # ======================================================================
        # 4. Budget mensili del mese corrente (calibrati su OK, WARNING, EXCEEDED)
        # ======================================================================
        budgets_data = [
            Budget(user_id=user.id, category="Abbonamenti", monthly_limit=Decimal("30.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Ristoranti", monthly_limit=Decimal("260.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Alimentari", monthly_limit=Decimal("270.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Svago", monthly_limit=Decimal("120.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Casa e Bollette", monthly_limit=Decimal("280.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Trasporti", monthly_limit=Decimal("160.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Shopping", monthly_limit=Decimal("200.00"), month=today.month, year=today.year),
        ]
        db.add_all(budgets_data)
        db.commit()

        print(
            f"Seed esteso completato! Utente: {user.email} "
            f"(ToS={'accettati' if accept_tos else 'da accettare'}), "
            f"{len(all_contacts)} contatti, {len(transactions_data)} spese confermate (8 mesi, ~34-38/mese), "
            f"{len(budgets_data)} budget ({today.month:02d}/{today.year})."
        )
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Popola SQLite con dataset esteso per ParsePay.")
    parser.add_argument(
        "--accept-tos",
        action="store_true",
        help="Marca subito l'informativa Privacy/ToS come accettata.",
    )
    args = parser.parse_args()
    seed_database(accept_tos=args.accept_tos)
