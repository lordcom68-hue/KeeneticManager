from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Protocol

from core.services.errors import KeeneticError

if TYPE_CHECKING:
    from core.services.rci_transport import RciTransport


class RciCommandClient(Protocol):
    transport: RciTransport
    timeout: float

    def extract_batch_rci_errors(self, data: Any) -> list[str]: ...
    def extract_explicit_rci_errors(self, data: Any) -> list[str]: ...
    def post_rci_query(
        self, payload: Any, *, timeout: float = 25.0,
    ) -> tuple[bool, Any, str]: ...


class RciCommandService:
    """RCI command encoding, request policy, and response interpretation.

    The transport still owns authentication and write replay protection.
    Keep client hooks for compatibility with services and callers that inject
    or override the facade's query and error handlers.
    """

    def __init__(self, client: RciCommandClient) -> None:
        self.client = client

    def execute_rci_batch(
        self,
        commands: list[dict[str, Any]],
        *,
        operation_name: str,
    ) -> tuple[bool, str]:
        try:
            response = self.client.transport.request(
                method="POST",
                path="/rci/",
                endpoint=f"batch:{operation_name}",
                required=True,
                timeout=max(self.client.timeout, 20),
                json_payload=commands,
                allow_reauthentication=True,
                retry_transient=False,
            )
        except KeeneticError as error:
            return False, f"{operation_name}: {error}"

        if response is None:
            return False, f"{operation_name}: пустой HTTP-ответ."

        try:
            response_data: Any = response.json()
        except ValueError:
            response_data = None

        errors = self.client.extract_batch_rci_errors(
            response_data
        )

        if errors:
            return (
                False,
                f"{operation_name}: " + "; ".join(errors),
            )

        return True, ""

    def post_rci_query(
        self,
        payload: Any,
        *,
        timeout: float = 25.0,
    ) -> tuple[bool, Any, str]:
        try:
            response = self.client.transport.request(
                method="POST",
                path="/rci/",
                endpoint="rci/query",
                required=True,
                timeout=max(self.client.timeout, timeout),
                json_payload=payload,
                allow_reauthentication=True,
                retry_transient=True,
            )
        except KeeneticError as error:
            return False, None, str(error)

        if response is None:
            return False, None, "Пустой HTTP-ответ."

        try:
            data: Any = response.json()
        except ValueError:
            data = response.text

        errors = self.client.extract_explicit_rci_errors(data)
        if errors:
            return False, data, "; ".join(errors)

        return True, data, ""

    def execute_parse_command(
        self,
        command: str,
    ) -> tuple[bool, str]:
        """
        Выполняет CLI-команду через RCI parse.

        Информационные сообщения успешных команд не считаются
        ошибками. Фактический результат проверяется отдельно
        через show/sc/interface.
        """
        success, _data, message = self.client.post_rci_query(
            {"parse": str(command)},
            timeout=15,
        )
        return success, message

    @staticmethod
    def extract_batch_rci_errors(
        data: Any,
    ) -> list[str]:
        """
        Извлекает только реальные ошибки из пакетного ответа RCI.
        Информационные сообщения успешных команд не считаются
        ошибками.
        """
        errors: list[str] = []

        def walk(value: Any) -> None:
            if isinstance(value, list):
                for item in value:
                    walk(item)
                return

            if not isinstance(value, dict):
                return

            status = str(
                value.get("status")
                or ""
            ).strip().lower()

            if status == "error":
                message = str(
                    value.get("message")
                    or value.get("error")
                    or value
                ).strip()

                if message:
                    errors.append(message)

            nested_status = value.get("status")

            if isinstance(nested_status, list):
                walk(nested_status)

            for key, nested in value.items():
                if key == "status":
                    continue

                if isinstance(
                    nested,
                    (dict, list),
                ):
                    walk(nested)

        walk(data)
        return list(
            dict.fromkeys(errors)
        )

    @staticmethod
    def extract_explicit_rci_errors(
        data: Any,
    ) -> list[str]:
        """
        Извлекает только явные ошибки.

        Поле message само по себе не считается ошибкой:
        Keenetic использует его и для успешных сообщений
        вида "name server ... added".
        """
        errors: list[str] = []

        def walk(value: Any) -> None:
            if isinstance(value, list):
                for item in value:
                    walk(item)
                return

            if not isinstance(value, dict):
                return

            status = str(
                value.get("status")
                or ""
            ).strip().lower()

            if status in {
                "error",
                "failed",
                "failure",
            }:
                message = str(
                    value.get("message")
                    or value.get("error")
                    or value
                ).strip()

                if message:
                    errors.append(message)

            explicit_error = value.get("error")

            if isinstance(explicit_error, str):
                text = explicit_error.strip()

                if text:
                    errors.append(text)

            elif isinstance(explicit_error, dict):
                walk(explicit_error)

            for key, nested in value.items():
                if key in {
                    "message",
                    "warning",
                    "error",
                }:
                    continue

                if isinstance(
                    nested,
                    (dict, list),
                ):
                    walk(nested)

        walk(data)

        return list(
            dict.fromkeys(errors)
        )

    @staticmethod
    def quote_cli_argument(
        value: str,
    ) -> str:
        """
        Безопасно оформляет один строковый аргумент CLI.
        """
        text = str(value or "")

        if re.fullmatch(
            r"[A-Za-z0-9_./:@+-]+",
            text,
        ):
            return text

        escaped = (
            text.replace("\\", "\\\\")
            .replace('"', '\\"')
        )
        return f'"{escaped}"'

    @staticmethod
    def redact_secrets_from_text(
        text: str,
        *secrets: str,
    ) -> str:
        """Удаляет известные секреты из сообщения роутера."""
        result = str(text or "")

        for secret in secrets:
            value = str(secret or "")

            if value:
                result = result.replace(value, "[REDACTED]")

        return result
