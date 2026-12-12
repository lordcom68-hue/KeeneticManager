from __future__ import annotations

import sqlite3
from time import monotonic
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QListWidgetItem,
    QMessageBox,
)

from core.credential_store import CredentialStoreError
from core.services.router_endpoint import parse_endpoint
from ui.dialogs.add_router_dialog import AddRouterDialog
from ui.message_boxes import ask_yes_no
from ui.widgets.router_list import (
    ROUTER_DETAIL_ROLE,
)

if TYPE_CHECKING:
    from ui.main_window import MainWindow


class RouterRosterController:
    """Own the saved-router list, search, management dialogs and fleet status painting."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window
        self._search_text_by_id: dict[int, str] = {}
        self._fleet_refresh_timer = QTimer(window)
        self._fleet_refresh_timer.setSingleShot(True)
        self._fleet_refresh_timer.timeout.connect(self.update_fleet_overview)

    def update_fleet_overview(self) -> None:
        window = self.window
        if not hasattr(window, "fleet_overview"):
            return
        self._fleet_refresh_timer.stop()
        rid = window.get_selected_router_id()
        selected = window.router_profiles_by_id.get(rid)
        fresh_states = {
            key: value
            for key, value in window.router_reachability.items()
            if key not in window.stale_router_reachability
        }
        window.fleet_overview.update_state(
            window.routers,
            selected,
            fresh_states,
            window.reachability_checkbox.isChecked(),
            window.router_monitor_ui_state(rid),
            bool(window.search_input.text().strip()),
        )

    def load_routers(self) -> None:
        window = self.window
        selected_router_id = window.get_selected_router_id()

        if selected_router_id is None:
            selected_router_id = self.saved_router_selection()

        def fingerprint(r):
            return r.get("local_ip"), r.get("keendns"), r.get("connection_mode")

        previous_profiles = {r["id"]: fingerprint(r) for r in window.routers}

        try:
            window.routers = window.database.get_routers()

        except sqlite3.Error as error:
            QMessageBox.critical(
                window,
                "Ошибка базы данных",
                str(error),
            )
            window.routers = []

        window.router_profiles_by_id = {int(router["id"]): router for router in window.routers}
        window.availability_controller.set_profiles(window.router_profiles_by_id)
        self._search_text_by_id = {
            router_id: self._search_text(router)
            for router_id, router in window.router_profiles_by_id.items()
        }
        unchanged = {
            r["id"] for r in window.routers if previous_profiles.get(r["id"]) == fingerprint(r)
        }
        for mapping in (window.router_reachability, window.router_reachable_address):
            for rid in set(mapping) - unchanged:
                mapping.pop(rid, None)
        window.stale_router_reachability.intersection_update(unchanged)
        window.persisted_router_status = {
            int(router["id"]): bool(router.get("status")) for router in window.routers
        }
        active_ids = set(window.persisted_router_status)
        window.router_self_check_controller.load_results(active_ids)
        window.last_seen_persisted_at = {
            router_id: timestamp
            for router_id, timestamp in window.last_seen_persisted_at.items()
            if router_id in active_ids
        }

        if window.search_input.text().strip():
            self.filter_routers(window.search_input.text())
        else:
            self.display_routers(window.routers, selected_router_id=selected_router_id)

        if hasattr(
            window,
            "router_status_worker",
        ):
            window.router_status_worker.set_routers(window.routers)

        window.statusBar().showMessage(f"Загружено роутеров: {len(window.routers)}")

    def display_routers(
        self,
        routers: list[dict],
        selected_router_id: int | None = None,
    ) -> None:
        window = self.window
        blocker = QSignalBlocker(window.router_list)
        window.router_items_by_id.clear()
        window.router_list.clear()
        selected_row = -1
        visible_ids = {int(router["id"]) for router in routers}
        complete_ids = window.router_profiles_by_id.keys()
        reordering_enabled = bool(
            len(routers) > 1
            and visible_ids == complete_ids
            and not window.search_input.text().strip()
        )
        window.router_list.set_reordering_enabled(reordering_enabled)

        for row, router in enumerate(routers):
            router_id = int(router["id"])
            reachability = window.router_reachability.get(router_id)
            monitor_result = window.connection_results.get(router_id)

            if (
                reachability is None
                and monitor_result is not None
                and bool(
                    getattr(
                        monitor_result,
                        "success",
                        False,
                    )
                )
            ):
                # Активная RCI-сессия сама подтверждает
                # доступность подключённого роутера.
                reachability = True

            status_state = window.router_status_state(
                reachability,
                checks_enabled=(window.reachability_checkbox.isChecked()),
            )

            item = QListWidgetItem(str(router["name"]))
            item.setData(
                window.ROUTER_ID_ROLE,
                router["id"],
            )
            item.setData(
                window.ROUTER_STATUS_ROLE,
                status_state,
            )
            # Перестановка реализована вручную в RouterListWidget.
            # Нативные флаги Qt DnD намеренно отключены, чтобы Qt
            # не удалял исходный элемент второй раз после переноса.
            item_flags = item.flags()
            item_flags &= ~Qt.ItemFlag.ItemIsDragEnabled
            item_flags &= ~Qt.ItemFlag.ItemIsDropEnabled
            item.setFlags(item_flags)

            self._describe_router_row(item, router, status_state)

            window.router_list.addItem(item)
            window.router_items_by_id[router_id] = item

            if router["id"] == selected_router_id:
                selected_row = row

        if selected_row >= 0:
            window.router_list.setCurrentRow(selected_row)

        filtered = bool(window.search_input.text().strip())
        if selected_row < 0 and not filtered and window.router_list.count() > 0:
            window.router_list.setCurrentRow(0)

        del blocker
        self.router_selected(window.router_list.currentItem(), None, persist_selection=not filtered)

    def _describe_router_row(self, item, profile, state):
        window = self.window
        rid = int(profile["id"])
        # An auth failure is actionable and different from an unreachable host.
        auth = window.last_monitor_results.get(rid)
        if state in {"online", "offline", "checking"} and rid in window.stale_router_reachability:
            state = "stale"
        elif (
            state in {"online", "checking"}
            and rid in window.router_monitors
            and getattr(auth, "connection_state", "") == "authentication_required"
        ):
            state = "authentication"
        words = {
            "online": "В сети",
            "offline": "Недоступен с этого ПК",
            "checking": "Проверка…",
            "unknown": "Проверка приостановлена",
            "authentication": "Требуется вход",
            "stale": "Доступность не подтверждена · проверяем",
        }
        route = window.router_reachable_address.get(rid, "")
        subtitle = words[state]
        if state == "online" and route:
            remote = parse_endpoint(profile.get("keendns"), remote=True)
            subtitle += " · " + ("KeenDNS" if remote and route == remote.url else "Локально")
        item.setData(window.ROUTER_STATUS_ROLE, state)
        item.setData(ROUTER_DETAIL_ROLE, subtitle)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{profile['name']}. {subtitle}")
        details = [str(profile["name"]), subtitle]
        for key, name in (
            ("local_ip", "Локальный IP"),
            ("keendns", "KeenDNS"),
            ("group_name", "Группа"),
        ):
            if profile.get(key):
                details.append(f"{name}: {profile[key]}")
        if state == "online" and route:
            details.append(f"Доступен через: {route}")
        item.setToolTip("\n".join(details))

    def save_router_order(
        self,
        router_ids: list[int],
    ) -> None:
        """Сохраняет порядок после внутреннего drag-and-drop."""
        window = self.window
        if window.search_input.text().strip():
            window.statusBar().showMessage(
                "Изменение порядка недоступно во время поиска",
                4000,
            )
            self.load_routers()
            return

        normalized = [int(value) for value in router_ids]
        expected_ids = {int(router["id"]) for router in window.routers}

        if set(normalized) != expected_ids:
            window.statusBar().showMessage(
                "Не удалось сохранить неполный порядок роутеров",
                5000,
            )
            self.load_routers()
            return

        try:
            window.database.set_router_order(normalized)
        except (sqlite3.Error, ValueError) as error:
            QMessageBox.critical(
                window,
                "Ошибка сохранения порядка",
                str(error),
            )
            self.load_routers()
            return

        routers_by_id = {int(router["id"]): router for router in window.routers}
        reordered: list[dict] = []

        for sort_order, router_id in enumerate(normalized):
            router = routers_by_id[router_id]
            router["sort_order"] = sort_order
            reordered.append(router)

        window.routers = reordered

        if hasattr(window, "router_status_worker"):
            window.router_status_worker.set_routers(window.routers)

        window.statusBar().showMessage(
            "Порядок роутеров сохранён",
            3000,
        )

    def set_router_monitor_ui_state(
        self,
        state: str,
    ) -> None:
        window = self.window
        window.router_action_panel.set_state(state)
        self.update_fleet_overview()
        self._update_router_management_actions()
        self._update_global_router_actions()

    def _update_router_management_actions(self) -> None:
        window = self.window
        router_id = window.get_selected_router_id()
        has_selection = router_id is not None
        busy = window._router_is_busy(router_id)
        enabled = has_selection and not busy

        window.edit_button.setEnabled(enabled)
        window.delete_button.setEnabled(enabled)

        if busy:
            reason = "Сначала отключите роутер и дождитесь остановки мониторинга"
            window.edit_button.setToolTip(reason)
            window.delete_button.setToolTip(reason)
        elif has_selection:
            window.edit_button.setToolTip("Изменить параметры выбранного роутера")
            window.delete_button.setToolTip("Удалить выбранный роутер")
        else:
            window.edit_button.setToolTip("Сначала выберите роутер")
            window.delete_button.setToolTip("Сначала выберите роутер")

    def _update_global_router_actions(self) -> None:
        window = self.window
        active_count = len(window.router_monitors)
        window.refresh_button.setEnabled(
            active_count > 0 or bool(window.routers and window.reachability_checkbox.isChecked())
        )
        window.refresh_button.setToolTip(
            (
                f"Обновить все подключённые роутеры ({active_count})"
                if active_count
                else "Проверить доступность сохранённых роутеров"
            )
        )

    def open_add_router_dialog(self) -> None:
        window = self.window
        dialog = AddRouterDialog(window)

        if dialog.exec() != AddRouterDialog.DialogCode.Accepted:
            return

        data = dialog.get_data()

        try:
            router_id = window.database.add_router(**data)

        except sqlite3.IntegrityError:
            QMessageBox.warning(
                window,
                "Не удалось сохранить",
                ("Роутер с таким KeenDNS-адресом уже существует."),
            )
            return

        except (
            sqlite3.Error,
            ValueError,
            CredentialStoreError,
        ) as error:
            QMessageBox.critical(
                window,
                "Ошибка сохранения",
                str(error),
            )
            return

        self.load_routers()
        window.select_router_by_id(router_id)

        window.statusBar().showMessage(
            f"Роутер «{data['name']}» добавлен",
            5000,
        )

    def open_edit_router_dialog(self) -> None:
        window = self.window
        router_id = window.get_selected_router_id()

        if router_id is None:
            return

        if window._router_is_busy(router_id):
            QMessageBox.warning(
                window,
                "Подключение выполняется",
                ("Нельзя изменять роутер, пока работает или завершается мониторинг."),
            )
            return

        router = window.database.get_router(router_id)

        if router is None:
            QMessageBox.warning(
                window,
                "Роутер не найден",
                "Запись отсутствует в базе данных.",
            )
            return

        dialog = AddRouterDialog(
            window,
            router_data=router,
        )

        if dialog.exec() != AddRouterDialog.DialogCode.Accepted:
            return

        data = dialog.get_data()

        try:
            window.database.update_router(
                router_id=router_id,
                **data,
            )

        except sqlite3.IntegrityError:
            QMessageBox.warning(
                window,
                "Не удалось сохранить",
                ("Другой роутер уже использует такой KeenDNS-адрес."),
            )
            return

        except (
            sqlite3.Error,
            ValueError,
            CredentialStoreError,
        ) as error:
            QMessageBox.critical(
                window,
                "Ошибка сохранения",
                str(error),
            )
            return

        window.connection_results.pop(
            router_id,
            None,
        )
        window.last_monitor_results.pop(router_id, None)

        self.load_routers()
        window.select_router_by_id(router_id)

        window.statusBar().showMessage(
            f"Роутер «{data['name']}» изменён",
            5000,
        )

    def delete_selected_router(self) -> None:
        window = self.window
        router_id = window.get_selected_router_id()

        if router_id is None:
            return

        if window._router_is_busy(router_id):
            QMessageBox.warning(
                window,
                "Подключение выполняется",
                ("Сначала отключите роутер и дождитесь остановки мониторинга."),
            )
            return

        router = window.database.get_router(router_id)

        if router is None:
            QMessageBox.warning(
                window,
                "Роутер не найден",
                "Запись отсутствует в базе данных.",
            )
            return

        answer = ask_yes_no(
            window,
            "Удалить роутер",
            (f"Удалить роутер «{router['name']}»?\n\nЭто действие нельзя отменить."),
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            window.database.delete_router(router_id)

        except (
            sqlite3.Error,
            CredentialStoreError,
        ) as error:
            QMessageBox.critical(
                window,
                "Ошибка удаления",
                str(error),
            )
            return

        window.connection_results.pop(
            router_id,
            None,
        )
        window.last_monitor_results.pop(router_id, None)

        self.load_routers()

        window.statusBar().showMessage(
            f"Роутер «{router['name']}» удалён",
            5000,
        )

    def router_selected(
        self,
        current: QListWidgetItem | None,
        previous: QListWidgetItem | None,
        *,
        persist_selection: bool = True,
    ) -> None:
        window = self.window
        window.router_connection_controller.router_selected(current, previous)
        window.availability_controller.select(current.data(window.ROUTER_ID_ROLE) if current else None)
        if current is not None and persist_selection:
            window.settings.setValue(
                "workspace/last_router_id", current.data(window.ROUTER_ID_ROLE)
            )
        self.update_fleet_overview()

    def saved_router_selection(self) -> int | None:
        window = self.window
        try:
            return int(window.settings.value("workspace/last_router_id", 0)) or None
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _search_text(router: dict) -> str:
        return " ".join(
            str(router.get(field) or "") for field in ("name", "local_ip", "keendns", "group_name")
        ).lower()

    def filter_routers(
        self,
        search_text: str,
    ) -> None:
        window = self.window
        search_text = search_text.strip().lower()
        selected_router_id = window.get_selected_router_id()
        if selected_router_id is None:
            selected_router_id = self.saved_router_selection()

        if not search_text:
            self.display_routers(
                window.routers,
                selected_router_id=selected_router_id,
            )
            return

        self.display_routers(
            [
                router
                for router in window.routers
                if search_text in self._search_text_by_id[int(router["id"])]
            ],
            selected_router_id=selected_router_id,
        )

    def persist_router_monitor_status(
        self,
        *,
        router_id: int,
        is_online: bool,
    ) -> None:
        """Сохраняет статус без постоянной записи SQLite."""
        window = self.window
        router_id = int(router_id)
        is_online = bool(is_online)
        previous = window.persisted_router_status.get(router_id)
        now = monotonic()
        last_seen_write = window.last_seen_persisted_at.get(
            router_id,
            0.0,
        )
        status_changed = previous is None or previous != is_online
        touch_last_seen = is_online and (
            status_changed or now - last_seen_write >= window.last_seen_write_interval_seconds
        )

        if not status_changed and not touch_last_seen:
            return

        window.database.update_router_status(
            router_id=router_id,
            status=is_online,
            touch_last_seen=touch_last_seen,
        )
        window.persisted_router_status[router_id] = is_online

        if touch_last_seen:
            window.last_seen_persisted_at[router_id] = now

        for router in window.routers:
            if int(router.get("id", -1)) == router_id:
                router["status"] = int(is_online)
                break

    def set_router_item_disconnected(self, router_id: int) -> None:
        window = self.window
        self._paint_status_item(router_id, window.router_reachability.get(router_id))

    def _paint_status_item(self, router_id: int, online: bool | None) -> None:
        window = self.window
        item = window.router_items_by_id.get(router_id)
        if item is not None:
            state = window.router_status_state(
                online, checks_enabled=window.reachability_checkbox.isChecked()
            )
            self._describe_router_row(item, window.router_profiles_by_id[router_id], state)

    def update_router_item_status(self, router_id: int, is_online: bool | None) -> None:
        window = self.window
        if router_id not in window.router_profiles_by_id:
            return
        self._paint_status_item(router_id, is_online)
        # A burst of background observations needs only one summary render.
        if not self._fleet_refresh_timer.isActive():
            self._fleet_refresh_timer.start(0)
