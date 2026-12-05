"""Public transport hold lookup for the Portfolio economic write fence."""

from sqlalchemy import Connection, text


def has_fill_delivery_holds(connection: Connection) -> bool:
    return connection.scalar(text("SELECT to_regclass('platform.fill_delivery_holds')")) is not None


def fill_delivery_is_held(connection: Connection, fill_id: str) -> bool:
    return has_fill_delivery_holds(connection) and (
        connection.scalar(
            text("SELECT 1 FROM platform.fill_delivery_holds WHERE fill_id=:id"),
            {"id": fill_id},
        )
        is not None
    )
