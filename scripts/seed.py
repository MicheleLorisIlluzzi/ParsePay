import argparse
import datetime as dt
from decimal import Decimal
import sys
from pathlib import Path

# Permette di lanciare lo script da qualsiasi directory (`python scripts/seed.py`)
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.database import SessionLocal, init_db
from backend.models import Budget, Contact, Split, SplitStatus, Transaction, User
from backend.repository import DatabaseRepository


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

        # Rubrica contatti UUID fittizi (FR3)
        marco = repo.create_contact(user.id, "Marco Rossi", alias="Marco")
        giulia = repo.create_contact(user.id, "Giulia Bianchi", alias="Giulia")
        luca = repo.create_contact(user.id, "Luca Verdi", alias="Luca")

        today = dt.date.today()

        def month_day(day: int) -> dt.date:
            """Restituisce una data valida nel mese corrente <= oggi."""
            return dt.date(today.year, today.month, max(1, min(day, today.day)))

        # Transazioni confermate fittizie (coprono spese personali, condivise, crediti/debiti e outlier)
        transactions_data = [
            # Ristoranti: 3 spese ordinarie (~20€) + 1 outlier straordinario (145€)
            Transaction(
                user_id=user.id,
                total_amount=Decimal("18.50"),
                date=month_day(3),
                category="Ristoranti",
                description="Pranzo veloce in centro",
                payer_id=user.id,
            ),
            Transaction(
                user_id=user.id,
                total_amount=Decimal("22.00"),
                date=month_day(9),
                category="Ristoranti",
                description="Panino con Luca",
                payer_id=user.id,
                splits=[
                    Split(contact_uuid=None, participant_name="Tu", share_amount=Decimal("11.00"), status=SplitStatus.SETTLED),
                    Split(contact_uuid=luca.uuid, participant_name=luca.display_name, share_amount=Decimal("11.00"), status=SplitStatus.PENDING),
                ],
            ),
            Transaction(
                user_id=user.id,
                total_amount=Decimal("24.00"),
                date=month_day(15),
                category="Ristoranti",
                description="Pizza da asporto",
                payer_id=user.id,
            ),
            Transaction(
                user_id=user.id,
                total_amount=Decimal("145.00"),
                date=month_day(19),
                category="Ristoranti",
                description="Cena di laurea straordinaria",
                payer_id=user.id,
            ),
            # Alimentari
            Transaction(
                user_id=user.id,
                total_amount=Decimal("42.30"),
                date=month_day(4),
                category="Alimentari",
                description="Spesa settimanale supermercato",
                payer_id=user.id,
            ),
            Transaction(
                user_id=user.id,
                total_amount=Decimal("38.70"),
                date=month_day(12),
                category="Alimentari",
                description="Spesa Conad",
                payer_id=user.id,
            ),
            Transaction(
                user_id=user.id,
                total_amount=Decimal("29.00"),
                date=month_day(21),
                category="Alimentari",
                description="Frutta e verdura mercato",
                payer_id=user.id,
            ),
            # Abbonamenti (supera il budget mensile di 25€ -> stato EXCEEDED)
            Transaction(
                user_id=user.id,
                total_amount=Decimal("15.99"),
                date=month_day(2),
                category="Abbonamenti",
                description="Spotify Family con Marco e Giulia",
                payer_id=user.id,
                splits=[
                    Split(contact_uuid=None, participant_name="Tu", share_amount=Decimal("5.33"), status=SplitStatus.SETTLED),
                    Split(contact_uuid=marco.uuid, participant_name=marco.display_name, share_amount=Decimal("5.33"), status=SplitStatus.SETTLED),
                    Split(contact_uuid=giulia.uuid, participant_name=giulia.display_name, share_amount=Decimal("5.33"), status=SplitStatus.PENDING),
                ],
            ),
            Transaction(
                user_id=user.id,
                total_amount=Decimal("12.99"),
                date=month_day(6),
                category="Abbonamenti",
                description="Abbonamento Netflix",
                payer_id=user.id,
            ),
            # Trasporti (una spesa anticipata da Marco -> debito tuo verso Marco)
            Transaction(
                user_id=user.id,
                total_amount=Decimal("35.00"),
                date=month_day(1),
                category="Trasporti",
                description="Abbonamento autobus mensile",
                payer_id=user.id,
            ),
            Transaction(
                user_id=user.id,
                total_amount=Decimal("30.00"),
                date=month_day(18),
                category="Trasporti",
                description="Benzina viaggio con Marco",
                payer_id=marco.uuid,
                splits=[
                    Split(contact_uuid=marco.uuid, participant_name=marco.display_name, share_amount=Decimal("15.00"), status=SplitStatus.SETTLED),
                    Split(contact_uuid=None, participant_name="Tu", share_amount=Decimal("15.00"), status=SplitStatus.PENDING),
                ],
            ),
            # Svago
            Transaction(
                user_id=user.id,
                total_amount=Decimal("20.00"),
                date=month_day(23),
                category="Svago",
                description="Cinema serale con Giulia",
                payer_id=user.id,
                splits=[
                    Split(contact_uuid=None, participant_name="Tu", share_amount=Decimal("10.00"), status=SplitStatus.SETTLED),
                    Split(contact_uuid=giulia.uuid, participant_name=giulia.display_name, share_amount=Decimal("10.00"), status=SplitStatus.PENDING),
                ],
            ),
        ]

        for tx in transactions_data:
            tx.confirm()
            db.add(tx)

        # Budget mensili del mese corrente (FR10)
        budgets_data = [
            Budget(user_id=user.id, category="Ristoranti", monthly_limit=Decimal("250.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Alimentari", monthly_limit=Decimal("180.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Abbonamenti", monthly_limit=Decimal("25.00"), month=today.month, year=today.year),
            Budget(user_id=user.id, category="Svago", monthly_limit=Decimal("60.00"), month=today.month, year=today.year),
        ]
        db.add_all(budgets_data)
        db.commit()

        print(
            f"Seed completato! Utente: {user.email} (ToS={'accettati' if accept_tos else 'da accettare'}), "
            f"3 contatti, {len(transactions_data)} spese confermate, {len(budgets_data)} budget ({today.month:02d}/{today.year})."
        )
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Popola SQLite con dataset fittizi per ParsePay.")
    parser.add_argument(
        "--accept-tos",
        action="store_true",
        help="Marca subito l'informativa Privacy/ToS come accettata.",
    )
    args = parser.parse_args()
    seed_database(accept_tos=args.accept_tos)
