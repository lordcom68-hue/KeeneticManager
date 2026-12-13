from __future__ import annotations

import queue
import threading
import time
from contextlib import nullcontext
from typing import Any

from PySide6.QtCore import QThread, Signal

from core.keenetic_client import (
    ConnectionResult,
    KeeneticClient,
)
from core.services.errors import KeeneticAuthenticationError
from core.services.reachability import ReachabilityTracker
from core.services.crash_report_service import report_background_exception
from core.router_action_dispatcher import RouterActionDispatcher
from core.router_action_models import RouterActionCancelled, RouterActionRequest


class RouterMonitor(QThread):
    """
    Постоянный фоновый монитор одного роутера.

    Поток владеет KeeneticClient и его requests.Session.
    Интерфейс получает только сигналы с готовыми результатами.

    Начиная с 0.19.3 каждое действие из очереди изолировано:
    ошибка одной команды не завершает поток мониторинга. Ручное
    обновление также выполняет один цикл даже при паузе.
    """

    updated = Signal(int, object)
    interface_action_completed = Signal(
        int,
        str,
        bool,
        str,
    )
    interface_reconnect_completed = Signal(
        int,
        str,
        bool,
        str,
    )
    interface_settings_completed = Signal(
        int,
        str,
        bool,
        str,
    )
    connection_creation_completed = Signal(
        int,
        str,
        bool,
        str,
        object,
    )
    wireless_scan_completed = Signal(
        int,
        str,
        bool,
        str,
        object,
    )
    connection_delete_completed = Signal(
        int,
        str,
        bool,
        str,
        object,
    )
    wifi_network_action_completed = Signal(
        int,
        str,
        bool,
        str,
        object,
    )
    wifi_client_access_completed = Signal(
        int,
        str,
        bool,
        str,
        object,
    )
    rescue_mode_action_completed = Signal(
        int,
        str,
        bool,
        str,
        object,
    )
    connection_protocol_change_completed = Signal(
        int,
        str,
        bool,
        str,
        object,
    )
    priorities_action_completed = Signal(
        int,
        bool,
        str,
        object,
    )
    diagnostic_action_completed = Signal(
        int,
        str,
        bool,
        str,
    )
    system_log_completed = Signal(
        int,
        bool,
        str,
        object,
    )
    router_self_check_progress = Signal(int, int, str)
    router_self_check_completed = Signal(
        int,
        bool,
        str,
        object,
    )
    router_update_completed = Signal(
        int,
        str,
        bool,
        str,
        object,
    )
    monitor_stopped = Signal(int)
    OFFLINE_RETRY_DELAYS_MS = (
        5_000,
        10_000,
        20_000,
        30_000,
    )
    HANDOFF_TIMEOUT_SECONDS = 90.0
    FIRMWARE_UPDATE_HANDOFF_SECONDS = 600.0
    HANDOFF_RETRY_DELAY_MS = 5_000
    OFFLINE_ACTIONS = frozenset(
        {"diagnostic_archive", "clear_diagnostics"}
    )
    READ_ONLY_ACTIONS = frozenset(
        {"system_log", "router_self_check", "router_update_check"}
    )
    ACTION_MAX_QUEUE_SECONDS = 12.0

    def __init__(
        self,
        router: dict,
        interval_ms: int = 2000,
        paused: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)

        self.router = dict(router)
        self.router_id = int(router["id"])

        self._interval_ms = max(
            1000,
            int(interval_ms),
        )
        self._running = True
        self._paused = bool(paused)
        self._refresh_requested = False
        self._offline_retry_level = 0
        self._authentication_blocked = False
        self._handoff_connection_mode = ""
        self._handoff_deadline = 0.0
        self._active_client: KeeneticClient | None = None
        self._action_session: object | None = None
        self._action_session_generation = 0

        self._wake_event = threading.Event()
        self._lock = threading.Lock()
        self._actions: queue.Queue[RouterActionRequest] = queue.Queue()
        self._offline_actions: queue.Queue[RouterActionRequest] = queue.Queue()

        self._reachability = ReachabilityTracker(
            failure_threshold=3
        )
        self._reachability.seed(
            router_id=self.router_id,
            online=bool(self.router.get("status", False)),
            address=str(
                self.router.get("last_connected_url")
                or self.router.get("local_ip")
                or self.router.get("keendns")
                or ""
            ),
        )

    def apply_reachability_state(
        self,
        result: ConnectionResult,
        client: KeeneticClient,
    ) -> ConnectionResult:
        """Подтверждает offline только после трёх подряд сбоев."""
        authentication_required = (
            str(getattr(result, "failure_kind", "") or "")
            .strip()
            .lower()
            == "authentication"
        )
        address = str(
            result.connected_url
            or client.base_url
            or ""
        )
        reachability = self._reachability.update(
            router_id=self.router_id,
            # Ответ 401/403 подтверждает доступность роутера, но
            # требует исправить учётные данные.
            probe_online=(
                True
                if authentication_required
                else bool(result.success)
            ),
            address=address,
        )

        result.consecutive_failures = (
            reachability.consecutive_failures
        )
        result.last_result_message = str(
            result.message or client.transport.last_result_message or ""
        )

        if result.success:
            self._authentication_blocked = False
            result.connection_state = "connected"
            result.confirmed_offline = False
            result.transient_failure_suppressed = False
            client.transport.record_monitor_state(
                "connected",
                result.last_result_message or "Связь подтверждена.",
            )
            return result

        if authentication_required:
            # The retry loop pauses on a rejected login. Never leave the UI
            # waiting for a handoff that cannot make any more progress.
            self._authentication_blocked = True
            self.complete_expected_handoff()
            result.connection_state = "authentication_required"
            result.confirmed_offline = False
            result.transient_failure_suppressed = False
            client.transport.record_monitor_state(
                "authentication_required",
                result.last_result_message
                or "Требуется проверить логин и пароль.",
            )
            return result

        handoff_mode = self.expected_handoff_mode()
        if handoff_mode:
            target_title = {
                "keendns": "через KeenDNS",
                "local": "по локальному адресу",
                "auto": "по доступному адресу профиля",
            }[handoff_mode]
            result.connection_state = "handoff"
            result.confirmed_offline = False
            result.transient_failure_suppressed = True
            result.last_result_message = (
                f"Ожидается подтверждение подключения {target_title}."
            )
            client.transport.record_monitor_state(
                "handoff",
                result.last_result_message,
            )
            return result

        if reachability.transient_failure_suppressed:
            result.connection_state = (
                "unstable"
                if reachability.consecutive_failures == 1
                else "retrying"
            )
            result.confirmed_offline = False
            result.transient_failure_suppressed = True
            client.transport.record_monitor_state(
                result.connection_state,
                result.last_result_message,
            )
            return result

        result.connection_state = "offline"
        result.confirmed_offline = True
        result.transient_failure_suppressed = False
        client.transport.record_monitor_state(
            "offline",
            result.last_result_message or "Роутер недоступен.",
        )
        return result

    def run(self) -> None:
        try:
            client = KeeneticClient(
                username=self.router.get(
                    "username"
                ) or "",
                password=self.router.get(
                    "password"
                ) or "",
                router_id=self.router_id,
            )
        except Exception as error:
            report_background_exception(
                "router_monitor.initialize",
                error,
                details={"router_id": self.router_id},
            )
            self.updated.emit(
                self.router_id,
                ConnectionResult(
                    success=False,
                    message=(
                        "Не удалось запустить мониторинг. "
                        "Подробности сохранены в диагностике."
                    ),
                    connection_state="internal_error",
                    failure_kind="internal",
                ),
            )
            self.monitor_stopped.emit(self.router_id)
            return

        with self._lock:
            self._active_client = client

        first_cycle = True

        try:
            while self.is_running():
                # Событие лишь будит поток. Устойчивое состояние
                # хранится во флагах и очереди, поэтому очищаем
                # старый wake до обработки текущего цикла.
                self._wake_event.clear()
                refreshed_by_action = (
                    self.process_actions(client)
                )

                if not self.is_running():
                    break

                if refreshed_by_action:
                    # Снимок уже отправлен после пакета команд.
                    # Не выполняем второй refresh в том же цикле.
                    if self.is_paused():
                        continue

                    self._wake_event.wait(
                        self.interval_ms() / 1000
                    )
                    continue

                force_refresh = (
                    self.consume_refresh_request()
                )

                if (
                    self._authentication_blocked
                    and not force_refresh
                ):
                    # Постоянная ошибка пароля не должна создавать
                    # бесконечные запросы и засорять журнал роутера.
                    self._wake_event.wait(0.25)
                    continue

                if (
                    self.is_paused()
                    and not force_refresh
                ):
                    self._wake_event.wait(0.25)
                    continue

                try:
                    if (
                        first_cycle
                        or not client.connected
                    ):
                        router = self.router_snapshot()
                        result = client.connect_to_router(
                            local_ip=router.get(
                                "local_ip"
                            ),
                            keendns=router.get(
                                "keendns"
                            ),
                            connection_mode=(
                                self.expected_handoff_mode()
                                or router.get("connection_mode", "auto")
                            ),
                        )
                        first_cycle = False
                    else:
                        result = client.refresh(
                            force_full=force_refresh
                        )

                except Exception as error:
                    # Ошибка обычного цикла обновления не должна
                    # уничтожать QThread. Закрываем клиент и даём
                    # следующему циклу выполнить переподключение.
                    report_background_exception(
                        "router_monitor.refresh",
                        error,
                        details={"router_id": self.router_id},
                    )
                    result = ConnectionResult(
                        success=False,
                        message=(
                            "Непредвиденная ошибка "
                            f"обновления: {error}"
                        ),
                    )

                if not self.is_running():
                    break

                if result.success:
                    self.complete_expected_handoff()

                result.action_session_generation = self._observe_action_session(
                    client, confirmed=result.success,
                )
                result = self.apply_reachability_state(
                    result,
                    client,
                )
                self.updated.emit(
                    self.router_id,
                    result,
                )

                if not result.success:
                    client.close()

                if result.connection_state == "authentication_required":
                    continue

                # После одноразового обновления при паузе сразу
                # возвращаемся к короткому ожиданию, а не ждём
                # весь период автообновления.
                if self.is_paused():
                    continue

                self._wake_event.wait(
                    self.next_cycle_delay_ms(result) / 1000
                )

        except Exception as error:
            report_background_exception(
                "router_monitor.run",
                error,
                details={"router_id": self.router_id},
            )
            if self.is_running():
                self.updated.emit(
                    self.router_id,
                    ConnectionResult(
                        success=False,
                        message=(
                            "Мониторинг остановлен из-за внутренней ошибки. "
                            "Подробности сохранены в диагностике."
                        ),
                        connection_state="internal_error",
                        failure_kind="internal",
                    ),
                )
        finally:
            with self._lock:
                self._active_client = None
                self._invalidate_action_session_locked()
            client.close()
            self.monitor_stopped.emit(
                self.router_id
            )

    def request_interface_state(
        self,
        interface_id: str,
        enabled: bool,
    ) -> None:
        self._put_action(
            "interface_state",
            (interface_id, enabled),
        )

    def request_interface_settings(
        self,
        interface_id: str,
        settings: dict,
    ) -> None:
        self._put_action(
            "interface_settings",
            (
                str(interface_id),
                dict(settings),
            ),
        )

    def request_create_cable_internet(
        self,
        settings: dict,
    ) -> None:
        self._put_action(
            "create_cable_internet",
            dict(settings),
        )

    def request_scan_wireless_isp(
        self,
        band: str,
    ) -> None:
        self._put_action(
            "scan_wireless_isp",
            str(band),
        )

    def request_create_wireless_isp(
        self,
        settings: dict,
    ) -> None:
        self._put_action(
            "create_wireless_isp",
            dict(settings),
        )

    def request_delete_wireless_isp(
        self,
        interface_id: str,
    ) -> None:
        self._put_action(
            "delete_wireless_isp",
            str(interface_id),
        )

    def request_create_wifi_network(
        self,
        settings: dict,
    ) -> None:
        self._put_action(
            "create_wifi_network",
            dict(settings),
        )

    def request_update_wifi_network(
        self,
        interface_ids: list[str],
        settings: dict,
    ) -> None:
        self._put_action(
            "update_wifi_network",
            (
                list(interface_ids),
                dict(settings),
            ),
        )

    def request_set_wifi_network_enabled(
        self,
        network_reference: object,
        enabled: bool,
    ) -> None:
        payload = (
            dict(network_reference)
            if isinstance(network_reference, dict)
            else network_reference
        )
        self._put_action(
            "set_wifi_network_enabled",
            (payload, bool(enabled)),
        )

    def request_rescue_mode(
        self,
        mode: str,
        context: dict[str, Any],
        *,
        expected_session_generation: int | None = None,
    ) -> bool:
        return self._put_action(
            "rescue_mode",
            (str(mode), dict(context)),
            expected_session_generation=expected_session_generation,
        )

    def request_delete_wifi_network(
        self,
        network_reference: object,
    ) -> None:
        payload = (
            dict(network_reference)
            if isinstance(network_reference, dict)
            else list(network_reference)
            if isinstance(network_reference, (list, tuple, set))
            else network_reference
        )
        self._put_action(
            "delete_wifi_network",
            payload,
        )

    def request_wifi_client_access(
        self,
        client_reference: dict[str, Any],
        *,
        allowed: bool,
    ) -> None:
        self._put_action(
            "wifi_client_access",
            (dict(client_reference), bool(allowed)),
        )

    def request_change_cable_protocol(
        self,
        interface_id: str,
        settings: dict,
    ) -> None:
        self._put_action(
            "change_cable_protocol",
            (str(interface_id), dict(settings)),
        )

    def request_delete_dedicated_wan(
        self,
        interface_id: str,
    ) -> None:
        self._put_action(
            "delete_dedicated_wan",
            str(interface_id),
        )

    def request_delete_wired_ipoe(
        self,
        interface_id: str,
    ) -> None:
        self._put_action(
            "delete_wired_ipoe",
            str(interface_id),
        )

    def request_delete_wired_pppoe(
        self,
        interface_id: str,
    ) -> None:
        self._put_action(
            "delete_wired_pppoe",
            str(interface_id),
        )

    def request_delete_wired_pptp(
        self,
        interface_id: str,
    ) -> None:
        self._put_action(
            "delete_wired_pptp",
            str(interface_id),
        )


    def request_delete_wired_l2tp(
        self,
        interface_id: str,
    ) -> None:
        self._put_action(
            "delete_wired_l2tp",
            str(interface_id),
        )

    def request_interface_reconnect(
        self,
        interface_id: str,
        *,
        expected_session_generation: int | None = None,
    ) -> bool:
        return self._put_action(
            "interface_reconnect",
            str(interface_id),
            expected_session_generation=expected_session_generation,
        )

    def request_internet_priorities(
        self,
        priorities: dict[str, int],
    ) -> None:
        self._put_action(
            "internet_priorities",
            dict(priorities),
        )

    def request_diagnostic_archive(
        self,
        destination: str,
        *,
        application_settings: dict[str, Any] | None = None,
    ) -> None:
        self._put_action(
            "diagnostic_archive",
            {
                "destination": str(destination),
                "application_settings": dict(
                    application_settings or {}
                ),
            },
        )

    def request_system_log(self, max_lines: int = 500) -> None:
        self._put_action(
            "system_log",
            int(max_lines),
        )

    def request_router_self_check(
        self,
        check_keys: tuple[str, ...] | list[str] | None = None,
    ) -> None:
        self._put_action(
            "router_self_check",
            tuple(str(key) for key in (check_keys or ())) or None,
        )

    def request_router_update_check(self) -> None:
        self._put_action("router_update_check", None)

    def request_router_update_channel(self, channel: str) -> None:
        self._put_action("router_update_channel", str(channel))

    def request_router_update_install(self, channel: str) -> None:
        self._put_action("router_update_install", str(channel))

    def request_clear_diagnostics(self) -> None:
        self._put_action(
            "clear_diagnostics",
            None,
        )

    @classmethod
    def _requires_live_session(cls, action_type: str) -> bool:
        # New command types are session-bound by default. Local diagnostics and
        # explicit read-only RCI requests do not share the write lifetime.
        return action_type not in cls.OFFLINE_ACTIONS | cls.READ_ONLY_ACTIONS

    @staticmethod
    def _current_action_session(client: KeeneticClient | None) -> object | None:
        if client is None or not client.connected:
            return None
        # Real RCI transport replaces this object on every reauthentication.
        return getattr(getattr(client, "transport", None), "session", client)

    def _invalidate_action_session_locked(self) -> None:
        self._action_session = None
        self._action_session_generation += 1

    def _observe_action_session(self, client: KeeneticClient, *, confirmed: bool) -> int | None:
        with self._lock:
            actual = self._current_action_session(client) if confirmed and self._running else None
            if actual is not self._action_session:
                self._invalidate_action_session_locked()
                self._action_session = actual
            return self._action_session_generation if actual is not None else None

    def _live_action_generation_locked(self) -> int | None:
        if (
            self._running
            and self._action_session is not None
            and self._action_session is self._current_action_session(self._active_client)
        ):
            return self._action_session_generation
        return None

    def current_action_session_generation(self) -> int | None:
        with self._lock:
            return self._live_action_generation_locked()

    def has_action_session(self, generation: int) -> bool:
        return generation == self.current_action_session_generation()

    def _put_action(
        self,
        action_type: str,
        payload: object,
        *,
        expected_session_generation: int | None = None,
    ) -> bool:
        normalized_type = str(action_type)
        bound = self._requires_live_session(normalized_type)
        with self._lock:
            generation = self._live_action_generation_locked() if bound else None
            # An approved preview belongs to the session that produced it,
            # not a replacement that appeared during or after the dialog.
            if expected_session_generation is not None and expected_session_generation != generation:
                return False
            request = RouterActionRequest(
                action_type=normalized_type,
                payload=payload,
                session_generation=generation,
                expires_at=(time.monotonic() + self.ACTION_MAX_QUEUE_SECONDS if bound else None),
            )
            target_queue = (
                self._offline_actions
                if normalized_type in self.OFFLINE_ACTIONS
                else self._actions
            )
            running = self._running
            if running:
                target_queue.put(request)
        if running:
            self._wake_event.set()
        else:
            self._cancel_queued_action(request, "мониторинг уже остановлен")
        return running

    def _queued_action_rejection(
        self, action: RouterActionRequest, client: KeeneticClient,
    ) -> str | None:
        with self._lock:
            if action.session_generation is None:
                return "на момент запроса не было активной сессии"
            if not self._running or (
                action.session_generation != self._action_session_generation
                or self._action_session is None
                or self._action_session is not self._current_action_session(client)
            ):
                return "сессия роутера завершилась или изменилась"
            if action.expires_at is None or time.monotonic() >= action.expires_at:
                return "истёк срок ожидания в очереди"
        return None

    def _cancel_queued_action(self, action: RouterActionRequest, reason: str) -> None:
        self.emit_action_failure(
            action_type=action.action_type,
            payload=action.payload,
            error=RouterActionCancelled(
                f"Команда не отправлена: {reason}. При необходимости повторите действие.",
            ),
        )

    def process_actions(
        self,
        client: KeeneticClient,
    ) -> bool:
        """
        Выполняет все накопленные действия и обновляет интерфейс
        один раз после всего пакета команд.

        Возвращает True, если пакет действий обработан и текущему циклу
        не требуется выполнять ещё одно обычное автообновление.
        """
        refresh_required = False
        action_processed = False

        deferred_read_actions: list[RouterActionRequest] = []
        for action_queue in (self._offline_actions, self._actions):
            # Work on this batch only. New GUI requests cannot indefinitely
            # postpone observation of a dropped connection.
            for _ in range(action_queue.qsize()):
                if not self.is_running():
                    break
                try:
                    action = action_queue.get_nowait()
                except queue.Empty:
                    break

                action_type = action.action_type
                payload = action.payload
                bound = self._requires_live_session(action_type)
                if bound:
                    reason = self._queued_action_rejection(action, client)
                    if reason:
                        self._cancel_queued_action(action, reason)
                        continue
                elif action_queue is self._actions and not client.connected:
                    deferred_read_actions.append(action)
                    continue

                action_processed = True
                transport = getattr(client, "transport", None)
                no_replay = getattr(transport, "without_automatic_write_replay", None)
                try:
                    with (no_replay() if bound and callable(no_replay) else nullcontext()):
                        refresh_required = (
                            self.process_action(
                                client=client,
                                action_type=action_type,
                                payload=payload,
                            )
                            or refresh_required
                        )
                except Exception as error:
                    report_background_exception(
                        "router_monitor.action",
                        error,
                        details={
                            "router_id": self.router_id,
                            "action_type": action_type,
                        },
                    )
                    self.emit_action_failure(
                        client=client,
                        action_type=action_type,
                        payload=payload,
                        error=error,
                    )

        for action in deferred_read_actions:
            self._actions.put(action)

        if refresh_required and self.is_running() and not self.expected_handoff_mode():
            self.emit_immediate_refresh(client)

            # Completion-сигнал обрабатывается GUI-потоком и в
            # старых обработчиках мог дополнительно вызвать
            # request_refresh(). Снимок уже свежий, поэтому такой
            # запрос объединяем с выполненным обновлением. Если
            # новый запрос появится позже, следующий цикл увидит его.
            self.consume_refresh_request()
            return True

        return action_processed and not self.has_refresh_request()

    def process_action(
        self,
        *,
        client: KeeneticClient,
        action_type: str,
        payload: object,
    ) -> bool:
        """Delegate one queued action to a focused action handler."""
        return RouterActionDispatcher(self).dispatch(
            client=client,
            action_type=action_type,
            payload=payload,
        )

    def emit_action_failure(
        self,
        *,
        client: KeeneticClient | None = None,
        action_type: str,
        payload: object,
        error: Exception,
    ) -> None:
        if isinstance(error, RouterActionCancelled):
            message = str(error)
        elif isinstance(error, KeeneticAuthenticationError):
            message = (
                "Сессия завершилась, роутер отклонил запрос. "
                "Перед повтором проверьте состояние роутера."
            )
        else:
            message = f"Результат операции неизвестен из-за непредвиденной ошибки: {error}"
        self._record_unexpected_failure(
            client,
            action_type,
            payload,
            message,
        )

        if action_type == "interface_state":
            interface_id = self._payload_interface_id(
                payload
            )
            self.interface_action_completed.emit(
                self.router_id,
                interface_id,
                False,
                message,
            )
            return

        if action_type == "interface_settings":
            interface_id = self._payload_interface_id(
                payload
            )
            self.interface_settings_completed.emit(
                self.router_id,
                interface_id,
                False,
                message,
            )
            return

        if action_type == "create_wired_ipoe":
            self.connection_creation_completed.emit(
                self.router_id,
                "ethernet.ipoe",
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type == "create_cable_internet":
            settings = (
                dict(payload)
                if isinstance(payload, dict)
                else {}
            )
            protocol = settings.get("protocol")
            protocol_type = (
                str(protocol.get("type") or "none")
                if isinstance(protocol, dict)
                else "none"
            ).strip().lower()
            self.connection_creation_completed.emit(
                self.router_id,
                (
                    {
                        "pppoe": "ethernet.pppoe",
                        "pptp": "ethernet.pptp",
                        "l2tp": "ethernet.l2tp",
                    }.get(protocol_type, "ethernet.ipoe")
                ),
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type == "scan_wireless_isp":
            self.wireless_scan_completed.emit(
                self.router_id,
                str(payload or ""),
                False,
                message,
                [],
            )
            return

        if action_type == "create_wireless_isp":
            self.connection_creation_completed.emit(
                self.router_id,
                "wireless.isp",
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type == "delete_wireless_isp":
            interface_id = str(payload or "")
            self.connection_delete_completed.emit(
                self.router_id,
                interface_id,
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type in {
            "create_wifi_network",
            "update_wifi_network",
            "set_wifi_network_enabled",
            "delete_wifi_network",
        }:
            operation = {
                "create_wifi_network": "create",
                "update_wifi_network": "update",
                "set_wifi_network_enabled": "state",
                "delete_wifi_network": "delete",
            }[action_type]
            self.wifi_network_action_completed.emit(
                self.router_id,
                operation,
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type == "wifi_client_access":
            if isinstance(payload, tuple) and payload:
                reference = payload[0]
            else:
                reference = {}
            mac = (
                str(reference.get("mac") or "")
                if isinstance(reference, dict)
                else ""
            )
            self.wifi_client_access_completed.emit(
                self.router_id,
                mac,
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type == "rescue_mode":
            if (
                isinstance(payload, tuple)
                and payload
            ):
                mode = str(payload[0] or "")
            else:
                mode = ""
            self.rescue_mode_action_completed.emit(
                self.router_id,
                mode,
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type == "change_cable_protocol":
            if (
                isinstance(payload, tuple)
                and len(payload) >= 1
            ):
                interface_id = str(payload[0] or "")
            else:
                interface_id = ""
            self.connection_protocol_change_completed.emit(
                self.router_id,
                interface_id,
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type in {
            "delete_dedicated_wan",
            "delete_wired_ipoe",
            "delete_wired_pppoe",
            "delete_wired_pptp",
            "delete_wired_l2tp",
        }:
            interface_id = str(payload or "")
            self.connection_delete_completed.emit(
                self.router_id,
                interface_id,
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        if action_type == "interface_reconnect":
            interface_id = str(payload or "")
            self.interface_reconnect_completed.emit(
                self.router_id,
                interface_id,
                False,
                message,
            )
            return

        if action_type == "internet_priorities":
            priorities = (
                dict(payload)
                if isinstance(payload, dict)
                else {}
            )
            self.priorities_action_completed.emit(
                self.router_id,
                False,
                message,
                priorities,
            )
            return

        if action_type == "system_log":
            self.system_log_completed.emit(
                self.router_id,
                False,
                message,
                [],
            )
            return

        if action_type == "router_self_check":
            self.router_self_check_completed.emit(
                self.router_id,
                False,
                message,
                None,
            )
            return

        if action_type in {
            "router_update_check",
            "router_update_channel",
            "router_update_install",
        }:
            operation = {
                "router_update_check": "check",
                "router_update_channel": "channel",
                "router_update_install": "install",
            }[action_type]
            self.router_update_completed.emit(
                self.router_id,
                operation,
                False,
                message,
                {"exception": type(error).__name__},
            )
            return

        operation = (
            "clear"
            if action_type == "clear_diagnostics"
            else "create"
        )
        self.diagnostic_action_completed.emit(
            self.router_id,
            operation,
            False,
            message,
        )

    @staticmethod
    def _record_operation(
        client: KeeneticClient | None,
        event_type: str,
        message: str,
        *,
        success: bool,
        details: dict[str, Any] | None = None,
        result_details: object = None,
    ) -> None:
        if client is None:
            return
        history = getattr(client, "operation_history_service", None)
        record = getattr(history, "record", None)
        if not callable(record):
            return
        safe_details = dict(details or {})
        result_state = (
            str(result_details.get("state") or "").strip().lower()
            if isinstance(result_details, dict)
            else ""
        )
        safe_details["state"] = (
            result_state
            if result_state in {
                "confirmed",
                "rejected",
                "unknown",
                "rolled_back",
                "partial",
            }
            else "confirmed"
            if success
            else "rejected"
        )
        try:
            record(
                str(event_type),
                str(message or ""),
                details=safe_details,
            )
        except (OSError, TypeError, ValueError):
            # История дополняет операцию и не должна влиять на её результат.
            return

    @staticmethod
    def _record_diagnostic_event(
        client: KeeneticClient | None,
        event_type: str,
        message: str,
        *,
        endpoint: str,
        success: bool,
        details: dict[str, Any] | None = None,
        result_details: object = None,
    ) -> None:
        if client is None:
            return
        diagnostics = getattr(client, "diagnostics", None)
        record_event = getattr(diagnostics, "record_event", None)
        if not callable(record_event):
            return
        safe_details = dict(details or {})
        result_state = (
            str(result_details.get("state") or "").strip().lower()
            if isinstance(result_details, dict)
            else ""
        )
        safe_details["state"] = (
            result_state
            if result_state in {
                "confirmed",
                "rejected",
                "unknown",
                "rolled_back",
                "partial",
            }
            else "confirmed"
            if success
            else "rejected"
        )
        safe_details["success"] = bool(success)
        try:
            record_event(
                str(event_type),
                str(message or ""),
                endpoint=str(endpoint),
                details=safe_details,
            )
        except (OSError, TypeError, ValueError):
            # Диагностика не должна менять результат команды роутера.
            return

    def _record_unexpected_failure(
        self,
        client: KeeneticClient | None,
        action_type: str,
        payload: object,
        message: str,
    ) -> None:
        event_type = {
            "interface_state": "interface_state",
            "create_wifi_network": "wifi_network",
            "update_wifi_network": "wifi_network",
            "set_wifi_network_enabled": "wifi_network",
            "delete_wifi_network": "wifi_network",
            "wifi_client_access": "wifi_client_access",
            "rescue_mode": "rescue_mode",
            "create_cable_internet": "wired_connection",
            "change_cable_protocol": "cable_protocol_change",
            "delete_dedicated_wan": "dedicated_wan",
        }.get(str(action_type))
        if not event_type:
            return
        operation = {
            "create_wifi_network": "create",
            "update_wifi_network": "update",
            "set_wifi_network_enabled": "state",
            "delete_wifi_network": "delete",
        }.get(str(action_type), str(action_type))
        details: dict[str, Any] = {
            "operation": operation,
            "display_name": self._safe_display_name(payload),
        }
        if action_type == "interface_state" and isinstance(payload, tuple):
            if len(payload) >= 1:
                details["interface_id"] = str(payload[0])
                details["display_name"] = str(payload[0])
            if len(payload) >= 2:
                details["requested_enabled"] = bool(payload[1])
        elif action_type == "wifi_client_access" and isinstance(payload, tuple):
            if len(payload) >= 2:
                details["allowed"] = bool(payload[1])
        elif action_type == "rescue_mode" and isinstance(payload, tuple):
            if payload:
                mode = str(payload[0] or "")
                details["operation"] = mode
                details["display_name"] = {
                    "rescuer": "Спасатель",
                    "rescued": "Спасаемый",
                    "mixed": "Смешанный",
                }.get(mode, mode)
        elif action_type == "create_cable_internet" and isinstance(payload, dict):
            mode = str(payload.get("mode") or "")
            protocol = payload.get("protocol")
            protocol_type = (
                str(protocol.get("type") or "none")
                if isinstance(protocol, dict)
                else "none"
            )
            if mode == "dedicated_wan":
                event_type = "dedicated_wan"
            details.update(
                {
                    "operation": "create",
                    "mode": mode,
                    "protocol": protocol_type,
                }
            )
        elif action_type == "change_cable_protocol" and isinstance(payload, tuple):
            if payload:
                details["source_interface_id"] = str(payload[0] or "")
                details["display_name"] = str(payload[0] or "")
            settings = payload[1] if len(payload) >= 2 else None
            if isinstance(settings, dict):
                details["target_protocol"] = str(
                    settings.get("target_protocol") or "none"
                )
        elif action_type == "delete_dedicated_wan":
            details.update(
                {
                    "operation": "delete",
                    "interface_id": str(payload or ""),
                    "display_name": str(payload or ""),
                }
            )
        self._record_operation(
            client,
            event_type,
            message,
            success=False,
            details=details,
        )
        self._record_diagnostic_event(
            client,
            event_type,
            message,
            endpoint="internet/operation",
            success=False,
            details=details,
        )

    @classmethod
    def _safe_display_name(cls, *values: object) -> str:
        for value in values:
            if isinstance(value, dict):
                for key in (
                    "display_name",
                    "ssid",
                    "name",
                    "title",
                    "interface_id",
                    "mac",
                ):
                    candidate = str(value.get(key) or "").strip()
                    if candidate:
                        return candidate
                nested = cls._safe_display_name(
                    *(
                        value.get(key)
                        for key in ("network", "reference", "client")
                    )
                )
                if nested:
                    return nested
            elif isinstance(value, (tuple, list)):
                nested = cls._safe_display_name(*value)
                if nested:
                    return nested
            elif isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @staticmethod
    def _payload_interface_id(
        payload: object,
    ) -> str:
        if (
            isinstance(payload, tuple)
            and payload
        ):
            return str(payload[0])
        return str(payload or "")

    def emit_immediate_refresh(
        self,
        client: KeeneticClient,
    ) -> None:
        """
        Отправляет свежий снимок сразу после изменения,
        даже когда автообновление выключено.
        """
        if not self.is_running():
            return

        try:
            if client.connected:
                result = client.refresh(force_full=True)
            else:
                router = self.router_snapshot()
                result = client.connect_to_router(
                    local_ip=router.get("local_ip"),
                    keendns=router.get("keendns"),
                    connection_mode=router.get(
                        "connection_mode",
                        "auto",
                    ),
                )
        except Exception as error:
            report_background_exception(
                "router_monitor.immediate_refresh",
                error,
                details={"router_id": self.router_id},
            )
            result = ConnectionResult(
                success=False,
                message=(
                    "Операция завершена, но немедленное "
                    f"обновление не выполнено: {error}"
                ),
            )

        result.action_session_generation = self._observe_action_session(
            client, confirmed=result.success,
        )
        result = self.apply_reachability_state(
            result,
            client,
        )

        if self.is_running():
            self.updated.emit(
                self.router_id,
                result,
            )

        if not result.success:
            client.close()

    def stop(self) -> None:
        active_client: KeeneticClient | None
        with self._lock:
            self._running = False
            self._invalidate_action_session_locked()
            active_client = self._active_client
        if active_client is not None:
            try:
                active_client.abort_pending_io()
            except Exception as error:
                report_background_exception(
                    "router_monitor.abort",
                    error,
                    details={"router_id": self.router_id},
                )
        self._wake_event.set()

    def request_refresh(self) -> None:
        """Запрашивает один цикл даже при выключенном автообновлении."""
        with self._lock:
            self._refresh_requested = True
        self._wake_event.set()

    def next_cycle_delay_ms(
        self,
        result: ConnectionResult,
    ) -> int:
        """Возвращает паузу с backoff для подтверждённого offline."""
        base_interval = self.interval_ms()
        if self.expected_handoff_mode():
            return max(base_interval, self.HANDOFF_RETRY_DELAY_MS)
        if (
            bool(result.success)
            or not bool(result.confirmed_offline)
        ):
            self._offline_retry_level = 0
            return base_interval

        delay_index = min(
            self._offline_retry_level,
            len(self.OFFLINE_RETRY_DELAYS_MS) - 1,
        )
        self._offline_retry_level += 1
        return max(
            base_interval,
            self.OFFLINE_RETRY_DELAYS_MS[delay_index],
        )

    def begin_expected_handoff(
        self,
        client: KeeneticClient,
        connection_mode: str,
        *,
        timeout_seconds: float | None = None,
    ) -> None:
        mode = str(connection_mode or "").strip().lower()
        if mode not in {"local", "keendns", "auto"}:
            return
        timeout = (
            self.HANDOFF_TIMEOUT_SECONDS
            if timeout_seconds is None
            else max(1.0, float(timeout_seconds))
        )
        with self._lock:
            self._invalidate_action_session_locked()
            self._handoff_connection_mode = mode
            self._handoff_deadline = time.monotonic() + timeout
            self._authentication_blocked = False
        client.close()
        self._wake_event.set()

    def expected_handoff_mode(self) -> str:
        with self._lock:
            mode = self._handoff_connection_mode
            if mode and time.monotonic() >= self._handoff_deadline:
                self._handoff_connection_mode = ""
                self._handoff_deadline = 0.0
                mode = ""
            return mode

    def complete_expected_handoff(self) -> None:
        with self._lock:
            self._handoff_connection_mode = ""
            self._handoff_deadline = 0.0

    def consume_refresh_request(self) -> bool:
        with self._lock:
            requested = self._refresh_requested
            self._refresh_requested = False
        return requested

    def has_refresh_request(self) -> bool:
        with self._lock:
            return bool(self._refresh_requested)

    def set_interval(
        self,
        interval_ms: int,
    ) -> None:
        with self._lock:
            self._interval_ms = max(
                1000,
                int(interval_ms),
            )
        self._wake_event.set()

    def set_paused(
        self,
        paused: bool,
    ) -> None:
        with self._lock:
            self._paused = bool(paused)
        self._wake_event.set()

    def router_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.router)

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def interval_ms(self) -> int:
        with self._lock:
            return self._interval_ms
