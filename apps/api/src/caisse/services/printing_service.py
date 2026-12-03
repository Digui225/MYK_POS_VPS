from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import status
from sqlalchemy.orm import Session

from caisse.core.errors import CaisseException
from caisse.domain.enums import PrintJobType
from caisse.domain.kitchen_rules import KitchenTicket, format_kitchen_ticket_text
from caisse.domain.payment_rules import format_receipt_text
from caisse.models.order import Order
from caisse.models.payment import Payment
from caisse.models.print_job import PrintJob
from caisse.models.print_terminal import PrintTerminal
from caisse.models.settings import EstablishmentSetting
from caisse.repositories.print_jobs import PrintJobRepository
from caisse.repositories.print_terminals import PrintTerminalRepository
from caisse.schemas.orders import KitchenTicketTarget
from caisse.schemas.printing import PrinterReport, PrintingStatusOut
from caisse.services.audit_service import AuditService

OFFLINE_THRESHOLD_SECONDS = 15
# Bon cuisine destiné au terminal d'un serveur et toujours en file après ce délai : le comptoir
# l'imprime à sa place (terminal éteint, sans papier, hors réseau).
KITCHEN_RELAY_SECONDS = 20


class PrintingService:
    def __init__(self, db: Session, agent_url: str | None = None):
        self.db = db
        self.agent_url = agent_url
        self.repo = PrintJobRepository(db)
        self.terminal_repo = PrintTerminalRepository(db)
        self.audit = AuditService(db)

    def _send_raw_esc_pos(self, *args: Any, **kwargs: Any) -> bool:
        """Méthode conservée pour compatibilité : en mode VPS, les travaux sont en file."""
        return True

    def _dispatch_job_to_agent(self, job: PrintJob) -> bool:
        """Compatibilité outbox : en mode test/fallback, marque le job comme imprimé."""
        if self._send_raw_esc_pos(b""):
            job.status = "DONE"
            job.printed_at = datetime.now(timezone.utc)
            return True
        return False

    def generate_receipt_content(
        self,
        order: Order,
        payments: list[Payment],
        cashier_name: str,
        is_duplicate: bool = False,
        fne_info: dict[str, Any] | None = None,
    ) -> str:
        setting = self.db.query(EstablishmentSetting).first()

        restaurant_info = {
            "name": (setting.restaurant_name if setting and setting.restaurant_name else "RESTAURANT MYK").upper(),
            "address": setting.address if setting and setting.address else "Abidjan, Plateau",
            "phone": setting.phone if setting and setting.phone else "+225 07 58 00 00 00",
            "ncc": setting.ncc if setting and setting.ncc else "2104598B",
            "rccm": setting.rccm if setting and setting.rccm else "CI-ABJ-2024-B-12345",
            "footer": setting.receipt_footer if setting and setting.receipt_footer else "Merci de votre visite · A tres bientot !",
        }

        order_info = {
            "order_number": order.order_number,
            "table_label": order.table.label if order.table else "Comptoir",
            "guests_count": order.guests_count,
            "cashier_name": cashier_name,
            "date_str": (order.paid_at or datetime.now(timezone.utc)).strftime("%d/%m/%Y %H:%M"),
        }

        items = []
        for it in order.items:
            if it.removed_at is None:
                items.append({
                    "name": it.product_name_snapshot,
                    "quantity": it.quantity,
                    "line_total_xof": it.line_total_xof,
                })

        payment_entries = []
        total_change = 0
        total_tendered = 0
        for p in payments:
            payment_entries.append({
                "method": p.method,
                "provider": p.provider,
                "amount_xof": p.amount_xof,
            })
            if p.change_xof:
                total_change += p.change_xof
            if p.tendered_xof:
                total_tendered += p.tendered_xof

        width = 32
        if setting and setting.print_width and setting.print_width >= 80:
            width = 42

        totals = {
            "total_ttc_xof": order.total_ttc_xof,
            "total_vat_xof": order.total_vat_xof,
            "vat_rate": int(setting.default_vat_rate) if setting and setting.default_vat_rate is not None else 0,
            "change_xof": total_change,
            "tendered_xof": total_tendered if total_tendered > 0 else None,
        }

        return format_receipt_text(
            restaurant_info=restaurant_info,
            order_info=order_info,
            items=items,
            payments=payment_entries,
            totals=totals,
            fne_info=fne_info,
            is_duplicate=is_duplicate,
            width=width,
        )

    def _print_width(self) -> int:
        setting = self.db.query(EstablishmentSetting).first()
        return 42 if setting and setting.print_width and setting.print_width >= 80 else 32

    def create_kitchen_ticket_job(
        self, order: Order, ticket: KitchenTicket, device_id: str | None = None
    ) -> tuple[PrintJob, KitchenTicketTarget]:
        """Bon cuisine d'un envoi (avec les prix, sans tiroir). Envoyé depuis le terminal d'un
        serveur relié à une imprimante prête : il sort là, et seulement là ; sinon au comptoir.
        Non validé : il part dans la même transaction que les lignes de l'envoi.

        Renvoie aussi où il part, pour le message du serveur : TERMINAL, COUNTER (pas de
        terminal relié à cet appareil) ou COUNTER_FALLBACK (terminal relié mais pas prêt)."""
        target = self._ready_server_terminal(device_id)
        where: KitchenTicketTarget
        if target is not None:
            where = "TERMINAL"
        elif device_id and self.terminal_repo.active_by_device(device_id) is not None:
            where = "COUNTER_FALLBACK"
        else:
            where = "COUNTER"
        width = self._print_width() if target is None else self._terminal_width(target)
        job = PrintJob(
            order_id=order.id,
            job_type=PrintJobType.ORDER_TICKET.value,
            content=format_kitchen_ticket_text(ticket, width=width),
            open_drawer=False,
            cut=True,
            is_duplicate=False,
            status="QUEUED",
            target_terminal_id=target.id if target is not None else None,
        )
        self.repo.add(job)
        self.db.flush()
        return job, where

    def _ready_server_terminal(self, device_id: str | None) -> PrintTerminal | None:
        """Imprimante du terminal du serveur, si elle s'est signalée à l'instant et a du papier.
        Sinon le bon part directement au comptoir, sans attendre le délai de relais."""
        if not device_id:
            return None
        terminal = self.terminal_repo.active_by_device(device_id)
        if terminal is None or terminal.last_seen_at is None:
            return None
        now = datetime.now(timezone.utc)
        if terminal.last_seen_at < now - timedelta(seconds=OFFLINE_THRESHOLD_SECONDS):
            return None
        printer = terminal.printer_status or {}
        if not printer.get("online") or printer.get("paper") == "empty":
            return None
        return terminal

    @staticmethod
    def _terminal_width(terminal: PrintTerminal) -> int:
        """Largeur rapportée par l'agent du terminal (32 caractères par défaut, papier 58 mm)."""
        width = (terminal.printer_status or {}).get("width")
        return width if isinstance(width, int) and 16 <= width <= 96 else 32

    def create_receipt_job(
        self,
        order: Order,
        payments: list[Payment],
        cashier_name: str,
        open_drawer: bool = False,
        is_duplicate: bool = False,
        fne_info: dict[str, Any] | None = None,
    ) -> PrintJob:
        content = self.generate_receipt_content(
            order=order,
            payments=payments,
            cashier_name=cashier_name,
            is_duplicate=is_duplicate,
            fne_info=fne_info,
        )

        job = PrintJob(
            order_id=order.id,
            job_type="DUPLICATE" if is_duplicate else "RECEIPT",
            content=content,
            open_drawer=open_drawer,
            cut=True,
            is_duplicate=is_duplicate,
            status="QUEUED",
        )
        self.repo.add(job)
        self.db.flush()
        return job

    def reprint_ticket(
        self,
        order: Order,
        cashier_name: str,
        user_id: str,
        device_id: str | None = None,
    ) -> PrintJob:
        from caisse.repositories import fne as fne_repo
        from caisse.services import fne_service

        # FNE de vente de la commande (pas un avoir) ; bloc fiscal seulement si elle est certifiée
        fne_info = fne_service.receipt_fne_info(fne_repo.sale_for_order(self.db, str(order.id)))

        payments = order.payments or []
        job = self.create_receipt_job(
            order=order,
            payments=payments,
            cashier_name=cashier_name,
            open_drawer=False,  # Pas d'ouverture tiroir sur duplicata
            is_duplicate=True,
            fne_info=fne_info,
        )

        self.audit.log(
            action="TICKET_REPRINTED",
            entity="ORDER",
            entity_id=order.id,
            user_id=user_id,
            after={"print_job_id": job.id, "is_duplicate": True},
            device_id=device_id,
        )
        self.db.commit()
        return job

    def print_z_report(
        self,
        session_id: str,
        cashier_name: str,
        user_id: str,
        device_id: str | None = None,
    ) -> PrintJob:
        from caisse.domain.payment_rules import format_z_report_text
        from caisse.services.cash_session_service import CashSessionService

        session_service = CashSessionService(self.db)
        z_report = session_service.get_z_report(session_id)

        setting = self.db.query(EstablishmentSetting).first()
        restaurant_info = {
            "name": (setting.restaurant_name if setting and setting.restaurant_name else "RESTAURANT MYK").upper(),
            "address": setting.address if setting and setting.address else "Abidjan, Plateau",
            "phone": setting.phone if setting and setting.phone else "+225 07 58 00 00 00",
            "ncc": setting.ncc if setting and setting.ncc else "2104598B",
            "rccm": setting.rccm if setting and setting.rccm else "CI-ABJ-2024-B-12345",
            "footer": "DOCUMENT FISCAL - CLOTURE DE CAISSE",
        }

        z_data = z_report.model_dump()
        z_data["cashier_name"] = cashier_name

        content = format_z_report_text(restaurant_info=restaurant_info, z_data=z_data, width=32)

        job = PrintJob(
            order_id=None,
            job_type="Z_REPORT",
            content=content,
            open_drawer=True,
            cut=True,
            is_duplicate=False,
            status="QUEUED",
        )
        self.repo.add(job)
        self.db.flush()

        self.audit.log(
            action="Z_REPORT_PRINTED",
            entity="CASH_SESSION",
            entity_id=session_id,
            user_id=user_id,
            after={"print_job_id": job.id},
            device_id=device_id,
        )
        self.db.commit()
        return job

    def _require_online_printer(self) -> PrintTerminal | None:
        """Vérifie qu'un terminal s'est manifesté récemment (moins de 15 s) et que son imprimante est en ligne."""
        from caisse.core.config import get_settings
        if get_settings().APP_ENV == "test":
            return None

        terminal, online = self._online_terminal()
        if terminal is None or not online:
            raise CaisseException(
                code="PRINT_AGENT_UNAVAILABLE",
                title="Agent d'impression non disponible",
                detail="Aucun agent d'impression n'est connecté à la caisse actuellement.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if terminal.printer_status.get("online") is False:
            raise CaisseException(
                code="PRINTER_UNAVAILABLE",
                title="Imprimante hors ligne",
                detail="L'imprimante est signalée hors ligne ou débranchée par l'agent.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return terminal

    def _online_terminal(self) -> tuple[PrintTerminal | None, bool]:
        terminal = self.terminal_repo.latest_seen()
        if terminal is None or terminal.last_seen_at is None:
            return terminal, False
        now = datetime.now(timezone.utc)
        online = terminal.last_seen_at >= (now - timedelta(seconds=OFFLINE_THRESHOLD_SECONDS))
        return terminal, online

    def manual_open_drawer(self, user_id: str, device_id: str | None = None) -> PrintJob:
        self._require_online_printer()
        job = PrintJob(
            order_id=None,
            job_type="DRAWER",
            content="",
            open_drawer=True,
            cut=False,
            is_duplicate=False,
            status="QUEUED",
        )
        self.repo.add(job)
        self.db.flush()

        self.audit.log(
            action="MANUAL_DRAWER_OPENED",
            entity="CASH_DRAWER",
            entity_id="drawer-01",
            user_id=user_id,
            after={"print_job_id": job.id},
            device_id=device_id,
        )
        self.db.commit()
        return job

    def print_test_ticket(
        self,
        user_id: str,
        device_id: str | None = None,
        custom_header: str | None = None,
        custom_footer: str | None = None,
        width: int = 32,
    ) -> PrintJob:
        self._require_online_printer()
        now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M:%S")
        content = (
            "================================\n"
            "       TICKET DE TEST POS       \n"
            "================================\n"
            f"Date: {now_str}\n"
            f"Terminal: {device_id or 'Comptoir'}\n"
            "--------------------------------\n"
            "Imprimante thermique ESC/POS OK\n"
            "Connexion VPS -> Caisse : ACTIVE\n"
            "Accents français : é è ê à ç\n"
            "================================\n"
            f"{custom_footer or 'FIN DU TEST'}\n"
        )
        job = PrintJob(
            order_id=None,
            job_type="TEST",
            content=content,
            open_drawer=False,
            cut=True,
            is_duplicate=False,
            status="QUEUED",
        )
        self.repo.add(job)
        self.db.flush()

        self.audit.log(
            action="TEST_TICKET_PRINTED",
            entity="PRINTER",
            entity_id="test",
            user_id=user_id,
            after={"print_job_id": job.id},
            device_id=device_id,
        )
        self.db.commit()
        return job

    def get_status(self) -> PrintingStatusOut:
        terminal, online = self._online_terminal()
        printer = terminal.printer_status if terminal is not None and online else {}
        return PrintingStatusOut(
            agent_online=online,
            printer_online=bool(printer.get("online")),
            paper=printer.get("paper"),
            width=printer.get("width"),
            agent_last_seen_at=terminal.last_seen_at if terminal is not None else None,
            queued_jobs=self.repo.queued_count(),
            failed_jobs=self.repo.failed_count(),
            last_success_at=self.repo.last_success_at(),
        )

    # --- Agent du terminal (Polling & Confirmation) ---

    def claim_next(self, terminal: PrintTerminal, printer: PrinterReport) -> PrintJob | None:
        """Interrogation de l'agent : note sa présence et l'état de l'imprimante,
        puis lui confie le plus ancien travail en file."""
        now = datetime.now(timezone.utc)
        terminal.last_seen_at = now
        terminal.printer_status = printer.model_dump()

        job = None
        if printer.online:
            job = self.repo.claim_next(
                terminal_id=terminal.id,
                is_counter=terminal.device_id is None,
                relay_before=now - timedelta(seconds=KITCHEN_RELAY_SECONDS),
            )
            if job is not None:
                job.status = "PRINTING"
                job.attempts = (job.attempts or 0) + 1
                job.claimed_at = now
                job.terminal_id = terminal.id

        self.db.commit()
        return job

    def report_result(
        self,
        terminal: PrintTerminal,
        job_id: str,
        printed: bool,
        error: str | None = None,
        device_id: str | None = None,
    ) -> PrintJob:
        job = self.repo.get_for_update(job_id)
        if not job:
            raise CaisseException(
                code="PRINT_JOB_NOT_FOUND",
                title="Travail introuvable",
                detail=f"Travail d'impression {job_id} introuvable.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        if job.terminal_id != terminal.id:
            raise CaisseException(
                code="PRINT_JOB_NOT_CLAIMED",
                title="Travail non assigné",
                detail="Ce travail d'impression est assigné à un autre terminal.",
                status_code=status.HTTP_409_CONFLICT,
            )

        final_status = "DONE" if printed else "FAILED"
        if job.status == final_status:
            return job  # Idempotent

        if job.status != "PRINTING":
            raise CaisseException(
                code="PRINT_JOB_NOT_CLAIMED",
                title="État invalide",
                detail=f"Le travail n'est pas en cours d'impression (statut={job.status}).",
                status_code=status.HTTP_409_CONFLICT,
            )

        if not printed and job.target_terminal_id is not None:
            return self._relay_to_counter(job, terminal, error, device_id)

        job.status = final_status
        if printed:
            job.printed_at = datetime.now(timezone.utc)
            job.error_message = None
        else:
            job.error_message = (error or "Échec signalé par l'agent d'impression")[:500]

        self.audit.log(
            action="PRINT_JOB_COMPLETED" if printed else "PRINT_JOB_FAILED",
            entity="PRINT_JOB",
            entity_id=job.id,
            user_id=None,
            after={
                "status": job.status,
                "job_type": job.job_type,
                "attempts": job.attempts,
                "terminal": terminal.name,
                "error": job.error_message,
            },
            device_id=device_id or terminal.name,
        )
        self.db.commit()
        return job

    def _relay_to_counter(
        self, job: PrintJob, terminal: PrintTerminal, error: str | None, device_id: str | None
    ) -> PrintJob:
        """Le terminal du serveur n'a pas pu imprimer son bon : il repart en file pour le
        comptoir, qui l'imprime au prochain passage de son agent."""
        job.status = "QUEUED"
        job.target_terminal_id = None
        job.terminal_id = None
        job.claimed_at = None
        job.error_message = (error or "Échec signalé par l'agent d'impression")[:500]
        self.audit.log(
            action="PRINT_JOB_RELAYED",
            entity="PRINT_JOB",
            entity_id=job.id,
            user_id=None,
            after={
                "status": job.status,
                "job_type": job.job_type,
                "attempts": job.attempts,
                "terminal": terminal.name,
                "error": job.error_message,
            },
            device_id=device_id or terminal.name,
        )
        self.db.commit()
        return job

    def get_job(self, job_id: str) -> PrintJob | None:
        """Récupère un travail d'impression par son identifiant."""
        return self.repo.get(job_id)

    def retry_job(self, job_id: str, user_id: str | None = None, device_id: str | None = None) -> PrintJob:
        job = self.repo.get_for_update(job_id)
        if not job:
            raise CaisseException(
                code="PRINT_JOB_NOT_FOUND",
                title="Travail introuvable",
                detail=f"Travail d'impression {job_id} introuvable.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        job.status = "QUEUED"
        job.claimed_at = None
        job.terminal_id = None
        job.target_terminal_id = None  # relancé depuis la caisse : il sort au comptoir
        job.error_message = None

        self.audit.log(
            action="PRINT_JOB_RETRY",
            entity="PRINT_JOB",
            entity_id=job.id,
            user_id=user_id,
            after={"status": "QUEUED"},
            device_id=device_id,
        )
        self.db.commit()
        return job
