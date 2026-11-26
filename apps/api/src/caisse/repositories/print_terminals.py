from sqlalchemy import select
from sqlalchemy.orm import Session

from caisse.models.print_terminal import PrintTerminal


class PrintTerminalRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, terminal_id: str) -> PrintTerminal | None:
        return self.db.get(PrintTerminal, terminal_id)

    def by_name(self, name: str) -> PrintTerminal | None:
        return self.db.scalar(select(PrintTerminal).where(PrintTerminal.name == name))

    def active_by_token_hash(self, token_hash: str) -> PrintTerminal | None:
        return self.db.scalar(
            select(PrintTerminal).where(
                PrintTerminal.token_hash == token_hash,
                PrintTerminal.revoked_at.is_(None),
            )
        )

    def active_by_device(self, device_id: str) -> PrintTerminal | None:
        """Terminal d'impression actif lié au navigateur `device_id` (terminal d'un serveur)."""
        return self.db.scalar(
            select(PrintTerminal).where(
                PrintTerminal.device_id == device_id,
                PrintTerminal.revoked_at.is_(None),
            )
        )

    def by_device(self, device_id: str) -> PrintTerminal | None:
        return self.db.scalar(select(PrintTerminal).where(PrintTerminal.device_id == device_id))

    def latest_seen(self) -> PrintTerminal | None:
        """Imprimante du comptoir vue le plus récemment (les terminaux des serveurs n'impriment
        ni tickets ni rapports : ils ne comptent pas)."""
        return self.db.scalar(
            select(PrintTerminal)
            .where(
                PrintTerminal.revoked_at.is_(None),
                PrintTerminal.last_seen_at.is_not(None),
                PrintTerminal.device_id.is_(None),
            )
            .order_by(PrintTerminal.last_seen_at.desc())
            .limit(1)
        )

    def list_all(self) -> list[PrintTerminal]:
        return list(
            self.db.scalars(
                select(PrintTerminal).order_by(PrintTerminal.name.asc())
            ).all()
        )

    def add(self, terminal: PrintTerminal) -> PrintTerminal:
        self.db.add(terminal)
        self.db.flush()
        return terminal
