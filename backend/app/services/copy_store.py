"""Authoritative owned-copy storage and its backwards-compatible JSON projection."""
from __future__ import annotations

import json
from datetime import datetime
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..discovery_models import (
    DiscoveryCache,
    DiscoverySettings,
    GameMergeRedirect,
    OwnedCopy,
    PhysicalItem,
    SteamAuditLog,
    SteamContentLink,
    SteamCopyTrash,
    SteamOwnedGame,
)
from ..models import Videogame


COPY_FIELDS = (
    "name", "platform", "format", "source", "store_url", "igdb_id", "price",
    "currency", "playtime_hours", "region",
)
# Fields that belong to the physical object rather than to one game on it.
SHARED_FIELDS = (
    "name", "platform", "format", "region", "source", "store_url", "igdb_id", "price", "currency",
)


def steam_scope(db: Session, user_id: int) -> str:
    settings = db.get(DiscoverySettings, user_id)
    return settings.steam_id if settings and settings.steam_id else ""


def adopt_legacy_scope(db: Session, user_id: int) -> str:
    """Attach pre-account-scoping Steam rows to the user's current account once."""
    scope = steam_scope(db, user_id)
    if not scope:
        return scope
    db.query(OwnedCopy).filter_by(user_id=user_id, steam_id="").filter(
        OwnedCopy.steam_appid.is_not(None)
    ).update({"steam_id": scope}, synchronize_session=False)
    for model in (SteamOwnedGame, SteamCopyTrash, SteamContentLink):
        db.query(model).filter_by(user_id=user_id, steam_id="").update(
            {"steam_id": scope}, synchronize_session=False,
        )
    # Match reviews also existed before account scoping, but importing it here
    # would create a circular model import; update through its mapped table.
    from ..discovery_models import SteamMatchReview
    db.query(SteamMatchReview).filter_by(user_id=user_id, steam_id="").update(
        {"steam_id": scope}, synchronize_session=False,
    )
    return scope


def record_audit(
    db: Session, user_id: int, action: str, *, steam_id: str | None = None,
    steam_appid: int | None = None, game_id: int | None = None,
    copy_id: str | None = None, details: dict | None = None,
) -> SteamAuditLog:
    row = SteamAuditLog(
        user_id=user_id, steam_id=steam_id if steam_id is not None else steam_scope(db, user_id),
        action=action, steam_appid=steam_appid, collection_game_id=game_id,
        copy_id=copy_id, details=json.dumps(details, ensure_ascii=False) if details else None,
    )
    db.add(row)
    return row


def resolve_game_id(db: Session, user_id: int, game_id: int) -> int:
    """Follow merge redirects so trash, wishlist and DLC targets never revive hidden cards."""
    seen: set[int] = set()
    current = game_id
    while current and current not in seen:
        seen.add(current)
        redirect = db.query(GameMergeRedirect).filter_by(user_id=user_id, merged_game_id=current).order_by(
            GameMergeRedirect.id.desc()
        ).first()
        if redirect is None:
            return current
        current = redirect.retained_game_id
    return current


def _legacy_items(game: Videogame) -> list[dict]:
    try:
        values = json.loads(game.copies or "[]")
    except (TypeError, ValueError):
        return []
    return values if isinstance(values, list) else []


def ensure_copies(db: Session, game: Videogame) -> list[OwnedCopy]:
    rows = db.query(OwnedCopy).filter_by(user_id=game.user_id, collection_game_id=game.id).order_by(
        OwnedCopy.position, OwnedCopy.id
    ).all()
    scope = steam_scope(db, game.user_id)
    by_id = {row.copy_id: row for row in rows}
    by_app = {row.steam_appid: row for row in rows if row.steam_appid}
    seen_ids: set[str] = set(by_id)
    seen_apps: set[int] = set(by_app)
    for position, value in enumerate(_legacy_items(game)):
        if not isinstance(value, dict):
            continue
        copy_id = str(value.get("id") or f"copy:{uuid4().hex}")
        appid = int(value.get("steam_appid") or 0) or None
        row = by_id.get(copy_id) or (by_app.get(appid) if appid else None)
        if row is not None:
            # Finish partially migrated rows without replacing relational values.
            for field in COPY_FIELDS:
                if getattr(row, field) in (None, "") and value.get(field) not in (None, ""):
                    setattr(row, field, value.get(field))
            if not row.steam_id and appid:
                row.steam_id = scope
            continue
        while copy_id in seen_ids:
            copy_id = f"copy:{uuid4().hex}"
        seen_ids.add(copy_id)
        if appid in seen_apps:
            appid = None
        if appid:
            seen_apps.add(appid)
        row = OwnedCopy(
            user_id=game.user_id, collection_game_id=game.id, copy_id=copy_id,
            position=position, name=value.get("name"), platform=str(value.get("platform") or ""),
            format=str(value.get("format") or "Any"), source=value.get("source"),
            region=value.get("region"),
            store_url=value.get("store_url"), igdb_id=value.get("igdb_id"),
            price=value.get("price"), currency=value.get("currency") or "EUR",
            playtime_hours=value.get("playtime_hours"), steam_id=scope if appid else "",
            steam_appid=appid, counts_toward_totals=bool(value.get("counts_toward_totals", True)),
            steam_imported=bool(value.get("steam_imported", appid and copy_id == f"steam:{appid}")),
        )
        db.add(row)
        rows.append(row)
    if rows:
        db.flush()
        project_game(db, game, rows)
    return rows


def _copy_dict_with_entitlement(
    row: OwnedCopy, entitlement: SteamOwnedGame | None, item_games: list[dict] | None = None,
) -> dict:
    result = {
        "id": row.copy_id, "name": row.name, "platform": row.platform,
        "format": row.format, "source": row.source, "store_url": row.store_url,
        "region": row.region,
        "igdb_id": row.igdb_id, "price": row.price, "currency": row.currency,
        "playtime_hours": row.playtime_hours,
        "steam_appid": row.steam_appid,
        "steam_imported": bool(row.steam_imported or (row.steam_appid and row.copy_id == f"steam:{row.steam_appid}")),
        "merged_from_game_id": row.merged_from_game_id,
        "counts_toward_totals": bool(row.counts_toward_totals),
    }
    if row.physical_item_id:
        # The other games stored on the same cartridge or disc.
        result["physical_item"] = {
            "id": row.physical_item_id,
            "games": [game for game in item_games or [] if game["id"] != row.collection_game_id],
        }
    if entitlement:
        result.update({
            "name": entitlement.name, "platform": "PC", "format": "Digital", "source": "Steam",
            "store_url": entitlement.store_url or result.get("store_url"),
            "igdb_id": entitlement.igdb_id or result.get("igdb_id"),
            "playtime_hours": entitlement.playtime_hours
            if entitlement.playtime_hours is not None else result.get("playtime_hours"),
            "steam_playtime_available": entitlement.playtime_hours is not None,
            "steam_active": bool(entitlement.active),
            "duplicate_of_appid": entitlement.duplicate_of_appid,
        })
    return result


def _item_games(db: Session, item_ids: set[int]) -> dict[int, list[dict]]:
    """The collection games linked to each physical item, in a single query."""
    if not item_ids:
        return {}
    linked = db.query(OwnedCopy.physical_item_id, Videogame.id, Videogame.name).join(
        Videogame, Videogame.id == OwnedCopy.collection_game_id,
    ).filter(OwnedCopy.physical_item_id.in_(item_ids)).order_by(Videogame.name, Videogame.id).all()
    result: dict[int, list[dict]] = {}
    for item_id, game_id, name in linked:
        games = result.setdefault(item_id, [])
        if not any(game["id"] == game_id for game in games):
            games.append({"id": game_id, "name": name})
    return result


def copy_dict(db: Session, row: OwnedCopy) -> dict:
    entitlement = None
    if row.steam_appid:
        entitlement = db.query(SteamOwnedGame).filter_by(
            user_id=row.user_id, steam_id=row.steam_id, steam_appid=row.steam_appid,
        ).first()
    item_games = _item_games(db, {row.physical_item_id}).get(row.physical_item_id) if row.physical_item_id else None
    return _copy_dict_with_entitlement(row, entitlement, item_games)


def project_games(db: Session, games: list[Videogame]) -> None:
    """Refresh collection copy projections with a constant number of queries.

    Startup migrations guarantee that relational copy rows exist. The legacy
    JSON is retained only for an installation that has not completed that
    migration yet; a GET request should not try to migrate hundreds of rows.
    """
    if not games:
        return
    user_ids = {game.user_id for game in games}
    game_ids = {game.id for game in games}
    rows = db.query(OwnedCopy).filter(
        OwnedCopy.user_id.in_(user_ids), OwnedCopy.collection_game_id.in_(game_ids),
    ).order_by(OwnedCopy.collection_game_id, OwnedCopy.position, OwnedCopy.id).all()
    rows_by_game: dict[int, list[OwnedCopy]] = {}
    for row in rows:
        rows_by_game.setdefault(row.collection_game_id, []).append(row)

    entitlements = db.query(SteamOwnedGame).filter(SteamOwnedGame.user_id.in_(user_ids)).all()
    entitlements_by_identity = {
        (row.user_id, row.steam_id, row.steam_appid): row for row in entitlements
    }
    games_by_item = _item_games(db, {row.physical_item_id for row in rows if row.physical_item_id})
    for game in games:
        game_rows = rows_by_game.get(game.id)
        if game_rows is None:
            # Preserve pre-migration JSON rather than turning a read into a
            # large write transaction. The startup migration will normalize it.
            continue
        values = [
            _copy_dict_with_entitlement(
                row,
                entitlements_by_identity.get((row.user_id, row.steam_id, row.steam_appid))
                if row.steam_appid else None,
                games_by_item.get(row.physical_item_id),
            )
            for row in game_rows
        ]
        game.copies = json.dumps(values) if values else None


def project_game(db: Session, game: Videogame, rows: list[OwnedCopy] | None = None) -> list[dict]:
    if rows is None:
        rows = db.query(OwnedCopy).filter_by(user_id=game.user_id, collection_game_id=game.id).order_by(
            OwnedCopy.position, OwnedCopy.id
        ).all()
    values = [copy_dict(db, row) for row in rows]
    game.copies = json.dumps(values) if values else None
    return values


def _snapshot(game: Videogame) -> str:
    fields = (
        "name", "description", "comments", "image_url", "status", "stopped_date", "start_year", "playtime_hours",
        "playtime_mode", "mark", "hype", "completion_date", "publication_year",
        "release_date", "completion_percentage", "tags", "dlcs", "old_copies", "hidden", "reviewed", "igdb_id",
    )
    return json.dumps({key: getattr(game, key, None) for key in fields})


def suppress_copy(db: Session, game: Videogame, row: OwnedCopy, *, reason: str = "deleted") -> SteamCopyTrash | None:
    if not row.steam_appid:
        return None
    # Build the complete snapshot before adding the required suppression row;
    # otherwise the entitlement lookup inside copy_dict can trigger an early
    # autoflush of a half-populated NOT NULL record.
    value = copy_dict(db, row)
    game_snapshot = _snapshot(game)
    kind = "copy" if value["steam_imported"] else "excluded"
    target = db.query(SteamCopyTrash).filter_by(
        user_id=game.user_id, steam_id=row.steam_id, steam_appid=row.steam_appid,
        collection_game_id=game.id, copy_id=row.copy_id, kind=kind,
    ).first()
    if target is None:
        target = SteamCopyTrash(
            user_id=game.user_id, steam_id=row.steam_id, steam_appid=row.steam_appid,
            name=row.name or game.name, collection_game_id=game.id,
            copy_id=row.copy_id, kind=kind, copy_data=json.dumps(value),
            game_data=game_snapshot,
        )
        db.add(target)
    target.name = value.get("name") or game.name
    if kind == "copy":
        entitlement = db.query(SteamOwnedGame).filter_by(
            user_id=game.user_id, steam_id=row.steam_id, steam_appid=row.steam_appid,
        ).first()
        target.image_url = (entitlement.image_url if entitlement else None) or game.image_url
        target.collection_game_name = game.name
        target.copy_data = json.dumps(value)
        target.game_data = game_snapshot
    else:
        target.in_trash = False
        target.image_url = None
        target.collection_game_name = None
        target.copy_data = "{}"
        target.game_data = None
    target.deleted_at = datetime.utcnow()
    record_audit(
        db, game.user_id, "copy_suppressed", steam_id=row.steam_id,
        steam_appid=row.steam_appid, game_id=game.id, copy_id=row.copy_id,
        details={"reason": reason, "game_name": game.name},
    )
    return target


def clear_copy_suppression(db: Session, user_id: int, steam_id: str, steam_appid: int, game_id: int | None = None) -> None:
    query = db.query(SteamCopyTrash).filter_by(
        user_id=user_id, steam_id=steam_id, steam_appid=steam_appid,
    ).filter(SteamCopyTrash.kind.in_(("copy", "excluded")))
    if game_id is not None:
        query = query.filter_by(collection_game_id=game_id)
    query.delete(synchronize_session=False)


def replace_from_payload(db: Session, game: Videogame, values: list[dict]) -> list[OwnedCopy]:
    """Apply a user edit while provider-owned identity fields remain immutable."""
    existing = ensure_copies(db, game)
    by_id = {row.copy_id: row for row in existing}
    incoming_ids: set[str] = set()
    incoming_apps: set[int] = set()
    result: list[OwnedCopy] = []
    shared_requests: list[tuple[OwnedCopy, object]] = []
    deleted_items: set[int] = set()
    for value in values:
        # "Delete from all its games": the copy leaves this game and every other one.
        row = by_id.get(str(value.get("id") or ""))
        if value.get("delete_shared") and row is not None and row.physical_item_id:
            deleted_items.add(row.physical_item_id)
    values = [value for value in values if not (
        value.get("delete_shared") and by_id.get(str(value.get("id") or ""))
        and by_id[str(value["id"])].physical_item_id in deleted_items
    )]
    for position, value in enumerate(values):
        copy_id = str(value.get("id") or f"copy:{uuid4().hex}")
        if copy_id in incoming_ids:
            raise HTTPException(422, "Every owned copy needs a unique ID.")
        incoming_ids.add(copy_id)
        row = by_id.get(copy_id)
        requested_appid = int(value.get("steam_appid") or 0) or None
        if row is None:
            if requested_appid:
                raise HTTPException(409, "Link new Steam copies with the Steam link button after saving the copy.")
            row = OwnedCopy(user_id=game.user_id, collection_game_id=game.id, copy_id=copy_id)
            db.add(row)
        elif row.steam_appid:
            if requested_appid != row.steam_appid:
                raise HTTPException(409, "A linked Steam copy can only be changed with Change linked Steam game or deleted.")
            if row.steam_appid in incoming_apps:
                raise HTTPException(422, "The same Steam game cannot appear twice on one collection card.")
            incoming_apps.add(row.steam_appid)
            entitlement = db.query(SteamOwnedGame).filter_by(
                user_id=game.user_id, steam_id=row.steam_id, steam_appid=row.steam_appid,
            ).first()
            row.name = entitlement.name if entitlement else row.name
            row.platform, row.format, row.source = "PC", "Digital", "Steam"
            row.store_url = entitlement.store_url if entitlement else row.store_url
            row.igdb_id = (entitlement.igdb_id if entitlement else None) or row.igdb_id
            if entitlement and entitlement.playtime_hours is not None:
                row.playtime_hours = entitlement.playtime_hours
            else:
                row.playtime_hours = value.get("playtime_hours")
                if row.playtime_hours is not None and row.playtime_hours < 0:
                    raise HTTPException(422, "Copy playtime cannot be negative.")
            row.price = value.get("price")
            row.currency = str(value.get("currency") or row.currency or "EUR")
            row.user_modified = True
            row.position, row.updated_at = position, datetime.utcnow()
            result.append(row)
            continue
        for field in COPY_FIELDS:
            setattr(row, field, value.get(field))
        row.platform = str(value.get("platform") or "")
        row.format = str(value.get("format") or "Any")
        row.currency = str(value.get("currency") or "EUR")
        if row.playtime_hours is not None and row.playtime_hours < 0:
            raise HTTPException(422, "Copy playtime cannot be negative.")
        row.position, row.user_modified, row.updated_at = position, True, datetime.utcnow()
        result.append(row)
        if "shared_games" in value:
            shared_requests.append((row, value.get("shared_games")))
    others: set[int] = set()
    for item_id in deleted_items:
        others |= delete_physical_item(db, game.user_id, item_id)
    removed_items: set[int] = set()
    for row in existing:
        if row.copy_id in incoming_ids or row.physical_item_id in deleted_items:
            continue
        if row.physical_item_id:
            # Removing a shared copy only takes this game off the object.
            removed_items.add(row.physical_item_id)
        suppress_copy(db, game, row)
        db.delete(row)
    db.flush()
    for row in result:
        if row.physical_item_id:
            others |= store_shared_edit(db, row)
    others |= prune_physical_items(db, removed_items)
    # Games added to or taken off a cartridge in the form are saved with it.
    for row, requested in shared_requests:
        others |= sync_shared_games(db, game, row, requested)
    others.discard(game.id)
    project_game(db, game, result)
    refresh_games(db, game.user_id, others)
    return result


# ---------------------------------------------------------------------------
# Physical items: one cartridge or disc that holds several collection games.
# ---------------------------------------------------------------------------

def _mirror_item(db: Session, item: PhysicalItem) -> set[int]:
    """Copy the shared fields onto every linked row; return the linked games."""
    rows = db.query(OwnedCopy).filter_by(user_id=item.user_id, physical_item_id=item.id).all()
    now = datetime.utcnow()
    for row in rows:
        for field in SHARED_FIELDS:
            setattr(row, field, getattr(item, field))
        row.updated_at = now
    return {row.collection_game_id for row in rows}


def store_shared_edit(db: Session, row: OwnedCopy) -> set[int]:
    """Store a user edit of a shared copy on its item; return other games that changed."""
    item = db.get(PhysicalItem, row.physical_item_id)
    if item is None or item.user_id != row.user_id:
        row.physical_item_id = None
        return set()
    if all(getattr(item, field) == getattr(row, field) for field in SHARED_FIELDS):
        return set()
    for field in SHARED_FIELDS:
        setattr(item, field, getattr(row, field))
    item.updated_at = datetime.utcnow()
    games = _mirror_item(db, item)
    games.discard(row.collection_game_id)
    return games


def prune_physical_items(db: Session, item_ids: set[int]) -> set[int]:
    """Dissolve items left with a single copy; return every game whose links changed."""
    affected: set[int] = set()
    if not item_ids:
        return affected
    db.flush()
    for item_id in item_ids:
        rows = db.query(OwnedCopy).filter_by(physical_item_id=item_id).all()
        affected |= {row.collection_game_id for row in rows}
        if len(rows) > 1:
            continue
        # The remaining copy keeps the shared details, price included.
        for row in rows:
            row.physical_item_id = None
        # Detach before deleting: SQLite enforces the item foreign key.
        db.flush()
        item = db.get(PhysicalItem, item_id)
        if item is not None:
            db.delete(item)
    db.flush()
    return affected


def refresh_games(db: Session, user_id: int, game_ids: set[int]) -> list[Videogame]:
    """Re-project copies of games changed through another card and invalidate open edits."""
    if not game_ids:
        return []
    games = db.query(Videogame).filter(Videogame.user_id == user_id, Videogame.id.in_(game_ids)).all()
    for game in games:
        project_game(db, game)
        game.version = (game.version or 1) + 1
    return games


def _owned_row(db: Session, game: Videogame, copy_id: str) -> OwnedCopy:
    ensure_copies(db, game)
    row = db.query(OwnedCopy).filter_by(
        user_id=game.user_id, collection_game_id=game.id, copy_id=copy_id,
    ).first()
    if row is None:
        raise HTTPException(404, f"{game.name} no longer has that copy. Reload and try again.")
    if row.steam_appid:
        raise HTTPException(409, "Steam copies belong to one Steam game and cannot be shared.")
    return row


def link_physical_item(
    db: Session, game: Videogame, row: OwnedCopy, target: Videogame, *,
    target_copy_id: str | None = None, price: float | None = None, set_price: bool = False,
) -> PhysicalItem:
    """Put another collection game on the same physical object as the copy ``row``.

    With ``target_copy_id`` an existing copy of the target game joins the object
    (grouping copies that were added separately); otherwise a new copy is created.
    When that copy is already on a cartridge, ``row`` joins that cartridge instead.
    """
    if target.id == game.id:
        raise HTTPException(422, "Choose a different game to share this copy with.")
    if row.steam_appid:
        raise HTTPException(409, "Steam copies belong to one Steam game and cannot be shared.")
    target_row = None
    if target_copy_id:
        target_row = _owned_row(db, target, target_copy_id)
        if target_row.physical_item_id:
            return _join_item(db, game, row, target_row.physical_item_id)
    item = db.get(PhysicalItem, row.physical_item_id) if row.physical_item_id else None
    if item is None:
        item = PhysicalItem(user_id=game.user_id, **{field: getattr(row, field) for field in SHARED_FIELDS})
        if target_row is not None:
            # Grouping two copies: details missing on this one come from the other,
            # so a copy added for a new game picks up the cartridge already recorded.
            for field in SHARED_FIELDS:
                if getattr(item, field) in (None, "", "Any") and getattr(target_row, field) not in (None, ""):
                    setattr(item, field, getattr(target_row, field))
        item.platform = item.platform or ""
        item.format = item.format or "Physical"
        item.currency = item.currency or "EUR"
        db.add(item)
        db.flush()
        row.physical_item_id = item.id
    elif db.query(OwnedCopy).filter_by(collection_game_id=target.id, physical_item_id=item.id).first():
        raise HTTPException(409, f"{target.name} is already on this item.")
    if target_row is None:
        ensure_copies(db, target)
        last = db.query(OwnedCopy).filter_by(collection_game_id=target.id).order_by(OwnedCopy.position.desc()).first()
        target_row = OwnedCopy(
            user_id=target.user_id, collection_game_id=target.id, copy_id=f"copy:{uuid4().hex}",
            position=(last.position + 1) if last else 0, currency=item.currency,
        )
        db.add(target_row)
    target_row.physical_item_id = item.id
    target_row.user_modified = True
    if set_price:
        item.price = price
    item.updated_at = datetime.utcnow()
    db.flush()
    _mirror_item(db, item)
    return item


def _join_item(db: Session, game: Videogame, row: OwnedCopy, item_id: int) -> PhysicalItem:
    """Put ``row`` on an existing cartridge; it takes that cartridge's details and price."""
    item = db.get(PhysicalItem, item_id)
    if item is None or item.user_id != game.user_id:
        raise HTTPException(404, "That cartridge or disc no longer exists. Reload and try again.")
    if row.physical_item_id == item.id:
        return item
    if row.physical_item_id:
        # This copy's own cartridge turns out to be the same object: merge them,
        # keeping the details and price of the one being joined.
        old_id = row.physical_item_id
        db.query(OwnedCopy).filter_by(physical_item_id=old_id).update(
            {"physical_item_id": item.id}, synchronize_session="fetch",
        )
        db.flush()
        old = db.get(PhysicalItem, old_id)
        if old is not None:
            db.delete(old)
    else:
        if db.query(OwnedCopy).filter_by(collection_game_id=game.id, physical_item_id=item.id).first():
            raise HTTPException(409, f"{game.name} is already on that cartridge or disc.")
        row.physical_item_id = item.id
    row.user_modified, item.updated_at = True, datetime.utcnow()
    db.flush()
    _mirror_item(db, item)
    return item


def sync_shared_games(db: Session, game: Videogame, row: OwnedCopy, requested: object) -> set[int]:
    """Make the games sharing ``row``'s object match the list sent by the form.

    Each entry is ``{"game_id": int, "copy_id"?: str}``; ``copy_id`` groups an
    existing copy of that game instead of creating a new one.
    """
    if row.steam_appid:
        return set()
    if not isinstance(requested, list):
        raise HTTPException(422, "The games on a shared copy must be a list.")
    wanted: dict[int, str | None] = {}
    for entry in requested:
        try:
            game_id = int(entry.get("game_id"))
        except (AttributeError, TypeError, ValueError):
            raise HTTPException(422, "Each game on a shared copy needs a game ID.")
        if game_id != game.id:
            wanted.setdefault(game_id, str(entry["copy_id"]) if entry.get("copy_id") else None)
    current: set[int] = set()
    if row.physical_item_id:
        current = {
            linked.collection_game_id
            for linked in db.query(OwnedCopy).filter_by(physical_item_id=row.physical_item_id)
        } - {game.id}
    affected: set[int] = set()
    for game_id in current - set(wanted):
        affected |= unlink_physical_item(db, game.user_id, row.physical_item_id, game_id)
    # Copies to group go first: joining a cartridge brings along the games already on it.
    for game_id, copy_id in sorted(wanted.items(), key=lambda entry: entry[1] is None):
        if game_id in current:
            continue
        if row.physical_item_id and db.query(OwnedCopy).filter_by(
            collection_game_id=game_id, physical_item_id=row.physical_item_id,
        ).first():
            continue
        target = db.query(Videogame).filter_by(id=game_id, user_id=game.user_id).first()
        if target is None:
            raise HTTPException(404, "A game added to this copy is no longer in your collection.")
        item = link_physical_item(db, game, row, target, target_copy_id=copy_id)
        affected |= {
            linked.collection_game_id for linked in db.query(OwnedCopy).filter_by(physical_item_id=item.id)
        }
    return affected


def unlink_physical_item(db: Session, user_id: int, item_id: int, game_id: int) -> set[int]:
    """Take one game off an object. Its copy stays as an ordinary copy without the price."""
    item = db.get(PhysicalItem, item_id)
    if item is None or item.user_id != user_id:
        raise HTTPException(404, "Shared item not found.")
    rows = db.query(OwnedCopy).filter_by(physical_item_id=item_id, collection_game_id=game_id).all()
    if not rows:
        raise HTTPException(404, "That game is not on this item.")
    affected = {row.collection_game_id for row in db.query(OwnedCopy).filter_by(physical_item_id=item_id).all()}
    for row in rows:
        row.physical_item_id = None
        # The price was paid once for the whole object, which keeps it.
        row.price = None
        row.user_modified, row.updated_at = True, datetime.utcnow()
    return affected | prune_physical_items(db, {item_id})


def delete_physical_item(db: Session, user_id: int, item_id: int) -> set[int]:
    """Remove the object and its copy from every game that held it."""
    item = db.get(PhysicalItem, item_id)
    if item is None or item.user_id != user_id:
        raise HTTPException(404, "Shared item not found.")
    rows = db.query(OwnedCopy).filter_by(physical_item_id=item_id).all()
    affected = {row.collection_game_id for row in rows}
    for row in rows:
        db.delete(row)
    db.flush()
    db.delete(item)
    db.flush()
    return affected


def next_shared_playtime_flag(db: Session, user_id: int, steam_id: str, appid: int) -> bool:
    """Only the first game linked to one entitlement counts it in account-wide totals."""
    return not db.query(OwnedCopy).filter_by(
        user_id=user_id, steam_id=steam_id, steam_appid=appid, counts_toward_totals=True,
    ).first()


def protect_linked_dlcs(db: Session, game: Videogame, raw_dlcs: str | None) -> str | None:
    """Lock provider fields and suppress a Steam DLC intentionally removed by the user."""
    try:
        incoming = json.loads(raw_dlcs or "[]")
        original = json.loads(game.dlcs or "[]")
    except (TypeError, ValueError):
        raise HTTPException(422, "DLC data must be a JSON list.")
    if not isinstance(incoming, list):
        raise HTTPException(422, "DLC data must be a JSON list.")
    incoming_by_app = {
        int(value.get("steam_appid")): value for value in incoming
        if isinstance(value, dict) and value.get("steam_appid")
    }
    original_by_app = {
        int(value.get("steam_appid")): value for value in original
        if isinstance(value, dict) and value.get("steam_appid")
    }
    links = db.query(SteamContentLink).filter_by(user_id=game.user_id, parent_game_id=game.id).all()
    linked_appids = {link.steam_appid for link in links}
    unknown = set(incoming_by_app) - linked_appids - set(original_by_app)
    for appid in unknown:
        value = incoming_by_app[appid]
        try:
            parent_appid = int(value.get("steam_parent_appid") or 0)
        except (TypeError, ValueError):
            parent_appid = 0
        cached = db.get(DiscoveryCache, f"steam-dlcs:{parent_appid}") if parent_appid > 0 else None
        try:
            catalog = json.loads(cached.payload) if cached else []
        except (TypeError, ValueError):
            catalog = []
        if not any(isinstance(item, dict) and item.get("appid") == appid for item in catalog):
            raise HTTPException(409, "Refresh the Steam DLC catalog before linking a DLC to Steam.")
    removed_catalog_rows = [
        row for row in original if isinstance(row, dict)
        and row.get("source") == "Steam catalog" and isinstance(row.get("steam_appid"), int)
        and row["steam_appid"] not in incoming_by_app
    ]
    for row in removed_catalog_rows:
        parent_appid = row.get("steam_parent_appid")
        if not isinstance(parent_appid, int) or parent_appid <= 0:
            parent_ids = {copy.steam_appid for copy in db.query(OwnedCopy).filter_by(
                user_id=game.user_id, collection_game_id=game.id,
            ).filter(OwnedCopy.steam_appid.is_not(None)).all()}
            parent_appid = next(iter(parent_ids)) if len(parent_ids) == 1 else None
        if not parent_appid:
            continue
        marker_key = f"steam-dlcs-import:{game.user_id}:{game.id}:{int(parent_appid)}"
        marker = db.get(DiscoveryCache, marker_key)
        if marker is None:
            marker = DiscoveryCache(key=marker_key, payload="[]")
            db.add(marker)
        try:
            seen = set(json.loads(marker.payload))
        except (TypeError, ValueError):
            seen = set()
        seen.add(int(row["steam_appid"]))
        marker.payload, marker.updated_at = json.dumps(sorted(seen)), datetime.utcnow()
    for link in links:
        value = incoming_by_app.get(link.steam_appid)
        entitlement = db.query(SteamOwnedGame).filter_by(
            user_id=game.user_id, steam_id=link.steam_id, steam_appid=link.steam_appid,
        ).first()
        if value is None:
            saved = original_by_app.get(link.steam_appid) or {
                "steam_appid": link.steam_appid, "name": link.name, "state": "not_started",
            }
            suppression = db.query(SteamCopyTrash).filter_by(
                user_id=game.user_id, steam_id=link.steam_id, steam_appid=link.steam_appid,
                collection_game_id=game.id, copy_id="", kind="dlc",
            ).first()
            if suppression is None:
                suppression = SteamCopyTrash(
                    user_id=game.user_id, steam_id=link.steam_id, steam_appid=link.steam_appid,
                    collection_game_id=game.id, copy_id="", kind="dlc",
                )
                db.add(suppression)
            suppression.name = (entitlement.name if entitlement else None) or link.name
            suppression.image_url = entitlement.image_url if entitlement else game.image_url
            suppression.collection_game_name = game.name
            suppression.copy_data = json.dumps(saved)
            suppression.game_data = _snapshot(game)
            suppression.deleted_at = datetime.utcnow()
            record_audit(
                db, game.user_id, "dlc_suppressed", steam_id=link.steam_id,
                steam_appid=link.steam_appid, game_id=game.id,
            )
            db.delete(link)
            continue
        value.update({
            "name": (entitlement.name if entitlement else None) or link.name,
            "source": "Steam", "platform": "PC", "format": "Digital",
            "steam_appid": link.steam_appid,
            "store_url": entitlement.store_url if entitlement else value.get("store_url"),
            "playtime_hours": entitlement.playtime_hours
            if entitlement and entitlement.playtime_hours is not None else value.get("playtime_hours"),
            "igdb_id": (entitlement.igdb_id if entitlement else None) or link.igdb_id,
        })
    return json.dumps(incoming) if incoming else None


def integrity_report(db: Session, user_id: int, repair: bool = False) -> dict:
    games = db.query(Videogame).filter_by(user_id=user_id).all()
    issues = {
        "projection_mismatches": 0,
        "missing_entitlements": 0,
        "multiple_playtime_primaries": 0,
        "merged_games_with_copies": 0,
    }
    repaired = 0
    for game in games:
        rows = db.query(OwnedCopy).filter_by(user_id=user_id, collection_game_id=game.id).order_by(
            OwnedCopy.position, OwnedCopy.id
        ).all()
        expected = [copy_dict(db, row) for row in rows]
        current = _legacy_items(game)
        if current != expected:
            issues["projection_mismatches"] += 1
            if repair:
                project_game(db, game, rows)
                repaired += 1
        if game.merged_into_game_id and rows:
            issues["merged_games_with_copies"] += 1
        for row in rows:
            if row.steam_appid and not db.query(SteamOwnedGame).filter_by(
                user_id=user_id, steam_id=row.steam_id, steam_appid=row.steam_appid,
            ).first():
                issues["missing_entitlements"] += 1
    groups: dict[tuple[str, int], list[OwnedCopy]] = {}
    for row in db.query(OwnedCopy).filter_by(user_id=user_id).filter(OwnedCopy.steam_appid.is_not(None)).all():
        groups.setdefault((row.steam_id, row.steam_appid), []).append(row)
    for rows in groups.values():
        counted = [row for row in rows if row.counts_toward_totals]
        if len(counted) != 1:
            issues["multiple_playtime_primaries"] += 1
            if repair:
                primary = min(rows, key=lambda row: row.id)
                for row in rows:
                    row.counts_toward_totals = row.id == primary.id
                repaired += 1
    return {
        "games": len(games),
        "copies": db.query(OwnedCopy).filter_by(user_id=user_id).count(),
        "steam_entitlements": db.query(SteamOwnedGame).filter_by(user_id=user_id).count(),
        "issues": issues,
        "healthy": not any(issues.values()),
        "repaired": repaired,
    }
