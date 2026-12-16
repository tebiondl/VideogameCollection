from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks, Query
from sqlalchemy.orm import Session
from typing import List, Annotated
import json
import os
import logging
import httpx
from uuid import uuid4
from datetime import datetime
from openai import OpenAI

from .. import schemas, models, database
from ..discovery_models import SteamCollectionLink
from .auth_router import get_current_user
from .igdb_router import _get_twitch_token, search_games
from ..services import copy_store, dlc_links, discovery
from ..services.title_matching import compare_titles

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/videogames", tags=["videogames"])

# In-memory progress tracker { user_id: { total, completed, status } }
auto_fill_progress = {}


def _copies_with_stable_ids(raw_copies: str | None) -> str | None:
    """Ensure every owned copy can carry an independent external identity."""
    if not raw_copies:
        return None
    try:
        copies = json.loads(raw_copies)
    except (TypeError, ValueError):
        return raw_copies
    if not isinstance(copies, list):
        return raw_copies
    for owned_copy in copies:
        if not isinstance(owned_copy, dict) or owned_copy.get("id"):
            continue
        appid = owned_copy.get("steam_appid")
        owned_copy["id"] = f"steam:{appid}" if appid else f"copy:{uuid4()}"
    return json.dumps(copies) if copies else None


def _protect_linked_steam_copies(db: Session, user_id: int, game: models.Videogame, raw_copies: str | None) -> str | None:
    """Compatibility wrapper around the authoritative relational copy store."""
    try:
        incoming = json.loads(raw_copies or "[]")
    except (TypeError, ValueError):
        incoming = []
    copy_store.replace_from_payload(db, game, incoming)
    return game.copies


def _read_tag_names(raw_tags: str | None) -> tuple[list[str], bool]:
    """Return normalized tag values and whether the source used JSON storage."""
    if not raw_tags:
        return [], False
    try:
        decoded = json.loads(raw_tags)
        if isinstance(decoded, list) and all(isinstance(value, str) for value in decoded):
            return [value.strip() for value in decoded if value.strip()], True
    except (json.JSONDecodeError, TypeError):
        pass
    return [value.strip() for value in raw_tags.split(",") if value.strip()], False


def _write_tag_names(tag_names: list[str], as_json: bool) -> str | None:
    if not tag_names:
        return None
    return json.dumps(tag_names) if as_json else ",".join(tag_names)


def _game_has_tag(game: models.Videogame, tag_name: str) -> bool:
    names, _ = _read_tag_names(game.tags)
    target = tag_name.casefold()
    return any(name.casefold() == target for name in names)


def _replace_game_tag(game: models.Videogame, old_name: str, new_name: str) -> bool:
    names, as_json = _read_tag_names(game.tags)
    old_key = old_name.casefold()
    new_key = new_name.casefold()
    replaced = False
    updated: list[str] = []
    seen: set[str] = set()
    for name in names:
        value = new_name if name.casefold() == old_key else name
        if name.casefold() == old_key:
            replaced = True
        if value.casefold() not in seen:
            updated.append(value)
            seen.add(value.casefold())
    if replaced:
        game.tags = _write_tag_names(updated, as_json)
    return replaced


def _clean_tag_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise HTTPException(status_code=422, detail="Tag name cannot be empty")
    if "," in cleaned:
        raise HTTPException(status_code=422, detail="Tag names cannot contain commas")
    return cleaned

from typing import Optional

def _search_igdb(search_query: str, client_id: str, token: str) -> List[dict]:
    body = (
        f'search "{search_query}"; '
        f'fields name, cover.image_id, summary, first_release_date, genres.name; '
        f'limit 10;'
    )
    resp = httpx.post(
        "https://api.igdb.com/v4/games",
        headers={
            "Client-ID": client_id,
            "Authorization": f"Bearer {token}",
            "Content-Type": "text/plain",
        },
        content=body.encode(),
        timeout=10,
    )
    if resp.status_code == 200:
        return resp.json()
    return []

def _evaluate_igdb_results_with_ai(client: OpenAI, original_name: str, results: List[dict]) -> Optional[dict]:
    if not results:
        return None
        
    candidates_text = ""
    for idx, r in enumerate(results, 1):
        summary = r.get('summary', 'No summary available')
        candidates_text += f"[{idx}] Title: {r.get('name', 'Unknown')}\nSummary: {summary}\n\n"
        
    prompt = f"""The user has saved a game in their library with the informal name: '{original_name}'.
Below are {len(results)} potential matches found on IGDB.

{candidates_text}
Which of these {len(results)} games is the correct match for the user's game '{original_name}'?
If one is a match, reply ONLY with its index number (e.g., '1', '2', etc.). Do not include any other text.
If none of them match the game the user most likely meant, reply ONLY with 'none'."""

    response = client.chat.completions.create(
        model="moonshot-v1-8k",
        messages=[
            {"role": "system", "content": "You are a highly accurate videogame metadata assistant. Respond ONLY with a number or 'none'."},
            {"role": "user", "content": prompt}
        ]
    )
    answer = response.choices[0].message.content.strip().lower()
    
    if answer == 'none':
        return None
        
    try:
        idx = int(answer) - 1
        if 0 <= idx < len(results):
            return results[idx]
    except ValueError:
        pass
        
    return None

def process_auto_fill(game_ids: List[int], overwrite: bool, user_id: int):
    auto_fill_progress[user_id] = {"total": len(game_ids), "completed": 0, "status": "running"}
    from dotenv import load_dotenv
    load_dotenv()
    
    db = database.SessionLocal()
    try:
        api_key = os.getenv("MOONSHOT_API_KEY")
        if not api_key:
            logger.error("MOONSHOT_API_KEY is missing")
            return
            
        client = OpenAI(
            api_key=api_key.strip(),
            base_url="https://api.moonshot.ai/v1",
        )
        
        client_id = os.getenv("TWITCH_SECRET_CLIENT_ID", "").strip()
        
        games = db.query(models.Videogame).filter(models.Videogame.id.in_(game_ids), models.Videogame.user_id == user_id).all()
        
        for game in games:
            if not overwrite:
                if game.description and game.image_url and game.publication_year:
                    if user_id in auto_fill_progress:
                        auto_fill_progress[user_id]["completed"] += 1
                    continue

            try:
                token = _get_twitch_token()
                
                # 1. Search with original name
                igdb_results = _search_igdb(game.name, client_id, token)
                
                # 2. Bulk evaluate with AI
                matched_game = _evaluate_igdb_results_with_ai(client, game.name, igdb_results)
                
                # 3. If no match, ask Kimi for a better search term and retry
                if not matched_game:
                    suggestion_prompt = f"What is the official IGDB name for the videogame '{game.name}'? Reply ONLY with the name itself."
                    suggestion_response = client.chat.completions.create(
                        model="moonshot-v1-8k",
                        messages=[
                            {"role": "system", "content": "You are a videogame database expert. Return ONLY the standard formal name."},
                            {"role": "user", "content": suggestion_prompt}
                        ]
                    )
                    suggested_name = suggestion_response.choices[0].message.content.strip().strip("'\"")
                    
                    if suggested_name and suggested_name.lower() != game.name.lower():
                        igdb_results_fallback = _search_igdb(suggested_name, client_id, token)
                        matched_game = _evaluate_igdb_results_with_ai(client, game.name, igdb_results_fallback)
                
                # 4. If we finally have a match, apply it
                if matched_game:
                    igdb_game = matched_game
                    
                    cover_url = None
                    if igdb_game.get("cover") and igdb_game["cover"].get("image_id"):
                        image_id = igdb_game["cover"]["image_id"]
                        cover_url = f"https://images.igdb.com/igdb/image/upload/t_cover_big/{image_id}.jpg"
                    
                    release_year = None
                    if igdb_game.get("first_release_date"):
                        import datetime
                        release_year = datetime.datetime.utcfromtimestamp(igdb_game["first_release_date"]).year
                        
                    summary = igdb_game.get("summary")
                    
                    if overwrite or not game.description:
                        game.description = summary if summary else game.description
                    if overwrite or not game.image_url:
                        game.image_url = cover_url if cover_url else game.image_url
                    if overwrite or not game.publication_year:
                        game.publication_year = release_year if release_year else game.publication_year
                        
                    db.commit()
                        
            except Exception as e:
                logger.error(f"Error processing {game.name}: {e}")
                db.rollback()
            
            # Increment progress for each game
            if user_id in auto_fill_progress:
                auto_fill_progress[user_id]["completed"] += 1

        if user_id in auto_fill_progress:
            auto_fill_progress[user_id]["status"] = "done"
            
    except Exception as e:
        logger.error(f"Error in background process: {e}")
        if user_id in auto_fill_progress:
            auto_fill_progress[user_id]["status"] = "error"
    finally:
        db.close()


@router.get("/tags", response_model=List[schemas.TagResponse])
def get_tags(
    current_user: Annotated[models.User, Depends(get_current_user)], 
    db: Session = Depends(database.get_db)
):
    global_tags = db.query(models.Tag).filter(models.Tag.user_id == None).all()
    user_tags = db.query(models.Tag).filter(models.Tag.user_id == current_user.id).all()
    
    # Auto-seed if exactly empty
    if not global_tags and not user_tags:
        default_names = ["Gacha", "Online", "Completed", "Multiplayer", "RPG", "Action", "Strategy"]
        for name in default_names:
            tag = models.Tag(name=name, user_id=None)
            db.add(tag)
        db.commit()
        global_tags = db.query(models.Tag).filter(models.Tag.user_id == None).all()
        
    return global_tags + user_tags

@router.post("/tags/global", response_model=schemas.TagResponse)
def create_global_tag(
    tag: schemas.TagCreate,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not authorized to create global tags")
        
    tag_name = _clean_tag_name(tag.name)
    existing = db.query(models.Tag).filter(models.Tag.user_id == None).all()
    if any(item.name.casefold() == tag_name.casefold() for item in existing):
        raise HTTPException(status_code=409, detail="A global tag with this name already exists")

    db_tag = models.Tag(name=tag_name, user_id=None)
    db.add(db_tag)
    db.commit()
    db.refresh(db_tag)
    return db_tag


@router.put("/tags/{tag_id}", response_model=schemas.TagResponse)
def update_tag(
    tag_id: int,
    tag_update: schemas.TagUpdate,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    db_tag = db.query(models.Tag).filter(models.Tag.id == tag_id).first()
    if not db_tag:
        raise HTTPException(status_code=404, detail="Tag not found")
    if db_tag.user_id is None and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not authorized to edit global tags")
    if db_tag.user_id is not None and db_tag.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to edit this tag")

    new_name = _clean_tag_name(tag_update.name)
    sibling_tags = db.query(models.Tag).filter(
        models.Tag.id != tag_id,
        models.Tag.user_id == db_tag.user_id,
    ).all()
    if any(item.name.casefold() == new_name.casefold() for item in sibling_tags):
        raise HTTPException(status_code=409, detail="A tag with this name already exists")

    old_name = db_tag.name
    if old_name.casefold() != new_name.casefold() or old_name != new_name:
        games_query = db.query(models.Videogame)
        imports_query = db.query(models.SmartImportItem)
        if db_tag.user_id is not None:
            games_query = games_query.filter(models.Videogame.user_id == db_tag.user_id)
            imports_query = imports_query.join(models.SmartImportSession).filter(
                models.SmartImportSession.user_id == db_tag.user_id
            )
        for game in games_query.all():
            _replace_game_tag(game, old_name, new_name)
        for item in imports_query.all():
            names, as_json = _read_tag_names(item.tags)
            old_key = old_name.casefold()
            if any(name.casefold() == old_key for name in names):
                updated = [new_name if name.casefold() == old_key else name for name in names]
                item.tags = _write_tag_names(list(dict.fromkeys(updated)), as_json)
        db_tag.name = new_name

    db.commit()
    db.refresh(db_tag)
    return db_tag


@router.get("/tags/{tag_id}/usage", response_model=schemas.TagUsageResponse)
def get_tag_usage(
    tag_id: int,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    db_tag = db.query(models.Tag).filter(models.Tag.id == tag_id).first()
    if not db_tag:
        raise HTTPException(status_code=404, detail="Tag not found")
    if db_tag.user_id is None and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not authorized to inspect this global tag")
    if db_tag.user_id is not None and db_tag.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to inspect this tag")

    query = db.query(models.Videogame, models.User.username).join(
        models.User, models.User.id == models.Videogame.user_id
    )
    if db_tag.user_id is not None:
        query = query.filter(models.Videogame.user_id == db_tag.user_id)
    games = [
        {
            "id": game.id,
            "name": game.name,
            "user_id": game.user_id,
            "username": username,
            "image_url": game.image_url,
            "status": game.status,
        }
        for game, username in query.all()
        if _game_has_tag(game, db_tag.name)
    ]
    return {"tag": db_tag, "games": games}


@router.post("/tags/{tag_id}/reassign", response_model=schemas.TagResponse)
def reassign_and_delete_tag(
    tag_id: int,
    reassignment: schemas.TagReassignment,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    db_tag = db.query(models.Tag).filter(models.Tag.id == tag_id).first()
    if not db_tag:
        raise HTTPException(status_code=404, detail="Tag not found")
    if db_tag.user_id is None and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not authorized to delete global tags")
    if db_tag.user_id is not None and db_tag.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to delete this tag")

    replacement_name = _clean_tag_name(reassignment.replacement_name)
    if replacement_name.casefold() == db_tag.name.casefold():
        raise HTTPException(status_code=422, detail="Choose a different replacement tag")

    replacement_tag = next((
        item for item in db.query(models.Tag).filter(models.Tag.user_id == db_tag.user_id).all()
        if item.id != tag_id and item.name.casefold() == replacement_name.casefold()
    ), None)
    if replacement_tag is None:
        replacement_tag = models.Tag(name=replacement_name, user_id=db_tag.user_id)
        db.add(replacement_tag)
        db.flush()

    games_query = db.query(models.Videogame)
    if db_tag.user_id is not None:
        games_query = games_query.filter(models.Videogame.user_id == db_tag.user_id)
    for game in games_query.all():
        _replace_game_tag(game, db_tag.name, replacement_tag.name)

    db.delete(db_tag)
    db.commit()
    db.refresh(replacement_tag)
    return replacement_tag

@router.delete("/tags/{tag_id}")
def delete_tag(
    tag_id: int,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    db_tag = db.query(models.Tag).filter(models.Tag.id == tag_id).first()
    if not db_tag:
        raise HTTPException(status_code=404, detail="Tag not found")
        
    # Only admin can delete global tags, and users can only delete their own tags
    if db_tag.user_id is None and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not authorized to delete global tags")
    elif db_tag.user_id is not None and db_tag.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to delete this tag")
        
    games_query = db.query(models.Videogame)
    if db_tag.user_id is not None:
        games_query = games_query.filter(models.Videogame.user_id == db_tag.user_id)
    if any(_game_has_tag(game, db_tag.name) for game in games_query.all()):
        raise HTTPException(
            status_code=409,
            detail="This tag is still assigned to games. Reassign those games before deleting it."
        )

    db.delete(db_tag)
    db.commit()
    return {"status": "ok"}

@router.post("/admin/migrate-playtime")
def migrate_playtime(
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not authorized")
        
    games = db.query(models.Videogame).filter(
        models.Videogame.playtime_hours.is_(None),
        models.Videogame.time_spent.isnot(None),
        models.Videogame.time_spent != ""
    ).all()
    
    if not games:
        return {"message": "No games to migrate", "migrated": 0}

    try:
        import os
        import json
        from openai import OpenAI
        from dotenv import load_dotenv
        
        load_dotenv()
        raw_key = os.getenv("MOONSHOT_API_KEY")
        if not raw_key:
            raise Exception("MOONSHOT_API_KEY missing")
        client = OpenAI(api_key=raw_key.strip(), base_url="https://api.moonshot.ai/v1")
        
        system_instruction = (
            "You are a helpful data extraction assistant. "
            "You will be given a JSON array of objects with 'id' and 'time_spent' strings. "
            "Your task is to estimate/extract a numeric float of hours played from the 'time_spent' string. "
            "For example: '50 hrs' -> 50.0, '2 weeks' -> 336.0, 'about 10 hours' -> 10.0, 'a bit' -> null. "
            "Return strictly a JSON array of objects with 'id' and 'playtime_hours'. Wrap in ```json ... ```"
        )

        batch_size = 50
        migrated_count = 0
        
        for i in range(0, len(games), batch_size):
            batch = games[i:i+batch_size]
            payload = [{"id": g.id, "time_spent": g.time_spent} for g in batch]
            
            response = client.chat.completions.create(
                model="kimi-k2.5",
                messages=[
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": json.dumps(payload)}
                ]
            )
            
            content = response.choices[0].message.content
            import re
            json_str = content
            json_match = re.search(r"```json\n(.*?)\n```", content, re.DOTALL)
            if json_match:
                json_str = json_match.group(1)
            else:
                fallback_match = re.search(r"```(.*?)```", content, re.DOTALL)
                if fallback_match:
                    json_str = fallback_match.group(1)
            
            try:
                results = json.loads(json_str.strip())
                for res in results:
                    g_id = res.get("id")
                    hours = res.get("playtime_hours")
                    if g_id is not None:
                        game = next((g for g in batch if g.id == g_id), None)
                        if game:
                            game.playtime_hours = float(hours) if hours is not None else 0.0
                            migrated_count += 1
            except Exception as e:
                print("Failed to parse chunk", e)
                
        db.commit()
        return {"message": "Migration completed", "migrated": migrated_count}
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Migration failed: {e}")

@router.get("/", response_model=List[schemas.VideogameResponse])
def get_videogames(
    current_user: Annotated[models.User, Depends(get_current_user)], 
    db: Session = Depends(database.get_db)
):
    games = db.query(models.Videogame).filter(
        models.Videogame.user_id == current_user.id,
    ).all()
    copy_store.project_games(db, games)
    return games


@router.get("/{game_id}/metadata-lookup")
def lookup_game_metadata(
    game_id: int,
    name: str = Query(..., min_length=1, max_length=200),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
):
    """Find one matching title, preferring IGDB and falling back to Steam."""
    game = db.query(models.Videogame).filter_by(id=game_id, user_id=current_user.id).first()
    if game is None:
        raise HTTPException(status_code=404, detail="Game not found")
    title = name.strip()
    if not title:
        raise HTTPException(status_code=422, detail="Enter a game name before looking up metadata.")

    def exact_match(candidate):
        match = compare_titles(title, candidate.get("name"))
        return match.compatible and match.automatic and match.score == 1.0

    try:
        igdb_results = search_games(q=title, limit=20, current_user=current_user)
        igdb_match = next((item for item in igdb_results if exact_match(item)), None)
        if igdb_match:
            return {
                "source": "IGDB", "name": igdb_match["name"],
                "description": igdb_match.get("summary"), "image_url": igdb_match.get("cover_url"),
                "publication_year": igdb_match.get("release_year"),
                "release_date": igdb_match.get("release_date"),
                "is_dlc": igdb_match.get("is_dlc", False),
                "parent_game_name": igdb_match.get("parent_game_name"),
                "igdb_id": igdb_match["igdb_id"],
            }
    except (HTTPException, httpx.HTTPError, ValueError, KeyError) as exc:
        logger.info("IGDB metadata lookup failed for game %s: %s", game_id, type(exc).__name__)

    try:
        with httpx.Client(timeout=20, headers={"User-Agent": "EpicTracker/1.0"}) as client:
            steam_match = next((item for item in discovery.steam_store_candidates(client, title) if exact_match(item)), None)
            if steam_match:
                fields = discovery.steam_details(db, client, steam_match["appid"])
                if exact_match(fields):
                    db.commit()  # Persist the existing Steam metadata cache.
                    return {"source": "Steam", **{
                        key: fields.get(key) for key in (
                            "name", "description", "image_url", "publication_year",
                            "release_date", "is_dlc", "parent_game_name",
                        )
                    }}
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.info("Steam metadata lookup failed for game %s: %s", game_id, type(exc).__name__)
    raise HTTPException(status_code=404, detail="No matching game was found on IGDB or Steam. Check the title and try again.")


@router.get("/{game_id}/steam-dlcs")
def lookup_steam_dlcs(
    game_id: int,
    name: str = Query(..., min_length=1, max_length=200),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
):
    """Preview the current public Steam catalog for a collection game's DLC editor."""
    game = db.query(models.Videogame).filter_by(id=game_id, user_id=current_user.id).first()
    if game is None:
        raise HTTPException(status_code=404, detail="Game not found")
    if game.is_dlc:
        raise HTTPException(status_code=400, detail="Select a base game to look up DLCs.")
    title = name.strip()
    if not title:
        raise HTTPException(status_code=422, detail="Enter a game name before looking up DLCs.")

    links = db.query(SteamCollectionLink).filter_by(
        user_id=current_user.id, collection_game_id=game_id,
    ).filter(SteamCollectionLink.steam_appid.is_not(None)).order_by(SteamCollectionLink.id).all()
    appids = list(dict.fromkeys(int(link.steam_appid) for link in links))[:5]
    source_name = game.name
    try:
        with httpx.Client(timeout=20, headers={"User-Agent": "EpicTracker/1.0"}) as client:
            if not appids:
                matches = []
                for item in discovery.steam_store_candidates(client, title):
                    match = compare_titles(title, item.get("name"))
                    if match.compatible and match.automatic and match.score >= 0.95:
                        matches.append((match.score, item))
                matches.sort(key=lambda pair: pair[0], reverse=True)
                if not matches or (len(matches) > 1 and matches[0][0] - matches[1][0] < 0.03):
                    raise HTTPException(status_code=404, detail="No clear Steam match was found. Check the game name or link its Steam copy.")
                source_name = matches[0][1]["name"]
                appids = [matches[0][1]["appid"]]

            dlcs = []
            seen = set()
            for appid in appids:
                for item in discovery.steam_dlc_catalog(db, client, appid, force_refresh=True):
                    dlc_id = item["appid"]
                    if dlc_id in seen:
                        continue
                    seen.add(dlc_id)
                    dlcs.append({
                        "name": item["name"], "state": "not_owned", "steam_appid": dlc_id,
                        "steam_parent_appid": appid,
                        "source": "Steam catalog", "image_url": item.get("image_url"),
                        "store_url": f"https://store.steampowered.com/app/{dlc_id}/",
                    })
            db.commit()  # Cache the fresh public catalog; the collection game is only changed on Save.
            return {"source_name": source_name, "dlcs": dlcs}
    except discovery.UpstreamRateLimit as exc:
        raise HTTPException(status_code=429, detail="Steam is rate limiting requests. Try again later.") from exc
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.info("Steam DLC lookup failed for game %s: %s", game_id, type(exc).__name__)
        raise HTTPException(status_code=502, detail="Steam DLC lookup is unavailable. Try again later.") from exc

@router.post("/check-similar", response_model=List[schemas.VideogameResponse])
def check_similar_game(
    name_payload: dict,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    """
    Expects json payload: {"name": "Game Name"}
    Returns structurally compatible games that closely match the title.
    """
    target_name = name_payload.get("name", "").strip()
    if not target_name:
        return []
        
    user_games = db.query(models.Videogame).filter(
        models.Videogame.user_id == current_user.id,
        models.Videogame.is_dlc.is_(False),
        models.Videogame.hidden.is_(False),
        models.Videogame.merged_into_game_id.is_(None),
    ).all()
    
    similar_games = []
    for game in user_games:
        match = compare_titles(target_name, game.name)
        if match.compatible and match.score >= 0.75:
            similar_games.append(game)
            
    copy_store.project_games(db, similar_games)
    return similar_games

@router.post("/", response_model=schemas.VideogameResponse)
def create_videogame(
    game: schemas.VideogameCreate, 
    current_user: Annotated[models.User, Depends(get_current_user)], 
    db: Session = Depends(database.get_db)
):
    game_data = game.model_dump()
    game_data["start_year"] = schemas.start_year_for_status(game)
    game_data.pop("version", None)
    raw_copies = _copies_with_stable_ids(game_data.pop("copies", None))
    game_data["user_modified_at"] = datetime.utcnow()
    new_game = models.Videogame(**game_data, user_id=current_user.id)
    db.add(new_game)
    db.flush()
    try:
        values = json.loads(raw_copies or "[]")
    except (TypeError, ValueError):
        values = []
    copy_store.replace_from_payload(db, new_game, values)
    dlc_links.sync_parent_to_children(db, new_game)
    dlc_links.sync_child_to_parent(db, new_game)
    db.commit()
    db.refresh(new_game)
    return new_game

@router.put("/{game_id}", response_model=schemas.VideogameResponse)
def update_videogame(
    game_id: int,
    game_update: schemas.VideogameCreate,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    db_game = db.query(models.Videogame).filter(
        models.Videogame.id == game_id,
        models.Videogame.user_id == current_user.id
    ).first()
    
    if not db_game:
        raise HTTPException(status_code=404, detail="Game not found or unauthorized")
        
    update_data = game_update.model_dump(exclude_unset=True)
    if update_data.get("status") == "Infinite":
        update_data["start_year"] = schemas.start_year_for_status(game_update, db_game)
    previous_parent_id = db_game.parent_game_id
    expected_version = update_data.pop("version", None)
    if expected_version is not None and expected_version != db_game.version:
        raise HTTPException(status_code=409, detail="This game changed after you opened it. Reload it before saving your edits.")
    if "copies" in update_data:
        update_data["copies"] = _copies_with_stable_ids(update_data.get("copies"))
        update_data["copies"] = _protect_linked_steam_copies(
            db, current_user.id, db_game, update_data.get("copies")
        )
    if "dlcs" in update_data:
        update_data["dlcs"] = copy_store.protect_linked_dlcs(db, db_game, update_data.get("dlcs"))
    for key, value in update_data.items():
        setattr(db_game, key, value)
    dlc_links.sync_parent_to_children(db, db_game)
    dlc_links.sync_child_to_parent(db, db_game, previous_parent_id=previous_parent_id)
    db_game.user_modified_at = datetime.utcnow()
    db_game.version = (db_game.version or 1) + 1
        
    db.commit()
    db.refresh(db_game)
    return db_game


@router.post("/copy-prices")
def set_copy_prices(
    payload: schemas.CopyPricesUpdate,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db),
):
    """Set the price paid on existing copies without touching anything else on the card."""
    by_game: dict[int, list[schemas.CopyPrice]] = {}
    for item in payload.prices:
        by_game.setdefault(item.game_id, []).append(item)
    games = db.query(models.Videogame).filter(
        models.Videogame.user_id == current_user.id, models.Videogame.id.in_(by_game),
    ).all()
    if len(games) != len(by_game):
        raise HTTPException(status_code=404, detail="Game not found or unauthorized")
    others: set[int] = set()
    for game in games:
        rows = copy_store.ensure_copies(db, game)
        by_copy = {row.copy_id: row for row in rows}
        for item in by_game[game.id]:
            row = by_copy.get(item.copy_id)
            if row is None:
                raise HTTPException(status_code=404, detail=f"{game.name} no longer has that copy. Reload and try again.")
            row.price, row.currency = item.price, item.currency
            row.user_modified, row.updated_at = True, datetime.utcnow()
            if row.physical_item_id:
                others |= copy_store.store_shared_edit(db, row)
        db.flush()
        copy_store.project_game(db, game, rows)
        game.version = (game.version or 1) + 1
    copy_store.refresh_games(db, current_user.id, others - set(by_game))
    db.commit()
    return {"updated": len(payload.prices)}


def _owned_game(db: Session, user_id: int, game_id: int) -> models.Videogame:
    game = db.query(models.Videogame).filter(
        models.Videogame.id == game_id, models.Videogame.user_id == user_id,
    ).first()
    if not game:
        raise HTTPException(status_code=404, detail="Game not found or unauthorized")
    return game


def _shared_copy_response(db: Session, user_id: int, game_ids: set[int]) -> dict:
    games = copy_store.refresh_games(db, user_id, game_ids)
    for game in games:
        game.user_modified_at = datetime.utcnow()
    db.commit()
    for game in games:
        db.refresh(game)
    return {"games": games}


@router.post("/{game_id}/copies/{copy_id}/shared-games", response_model=schemas.SharedCopyGames)
def share_copy_with_game(
    game_id: int,
    copy_id: str,
    payload: schemas.SharedCopyLink,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db),
):
    """Mark another game as stored on the same cartridge or disc as this copy."""
    game = _owned_game(db, current_user.id, game_id)
    target = _owned_game(db, current_user.id, payload.target_game_id)
    item = copy_store.link_physical_item(
        db, game, copy_store._owned_row(db, game, copy_id), target, target_copy_id=payload.target_copy_id,
        price=payload.price, set_price="price" in payload.model_fields_set,
    )
    linked = {row.collection_game_id for row in db.query(copy_store.OwnedCopy).filter_by(physical_item_id=item.id)}
    return _shared_copy_response(db, current_user.id, linked)


@router.delete("/physical-items/{item_id}/games/{game_id}", response_model=schemas.SharedCopyGames)
def unshare_copy_from_game(
    item_id: int,
    game_id: int,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db),
):
    """Take one game off a shared object; its copy stays as an ordinary copy."""
    affected = copy_store.unlink_physical_item(db, current_user.id, item_id, game_id)
    return _shared_copy_response(db, current_user.id, affected)


@router.delete("/physical-items/{item_id}", response_model=schemas.SharedCopyGames)
def delete_shared_copy(
    item_id: int,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db),
):
    """Remove a shared cartridge or disc from every game that holds it."""
    affected = copy_store.delete_physical_item(db, current_user.id, item_id)
    return _shared_copy_response(db, current_user.id, affected)


@router.delete("/{game_id}")
def delete_videogame(
    game_id: int,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    db_game = db.query(models.Videogame).filter(
        models.Videogame.id == game_id,
        models.Videogame.user_id == current_user.id
    ).first()
    
    if not db_game:
        raise HTTPException(status_code=404, detail="Game not found or unauthorized")
    dlc_links.detach_game(db, db_game)
    # A deleted collection record must not leave a Steam app pinned to a
    # missing target. Its next owned-library sync may then be matched again.
    from ..discovery_models import SteamCollectionLink, SteamMatchReview, WantedGame
    shared_items: set[int] = set()
    for owned_copy in copy_store.ensure_copies(db, db_game):
        copy_store.suppress_copy(db, db_game, owned_copy, reason="game_deleted")
        if owned_copy.physical_item_id:
            shared_items.add(owned_copy.physical_item_id)
        db.delete(owned_copy)
    # Other games on a shared cartridge keep it; one left alone becomes an ordinary copy.
    others = copy_store.prune_physical_items(db, shared_items)
    others.discard(db_game.id)
    copy_store.refresh_games(db, current_user.id, others)
    db.query(SteamMatchReview).filter_by(
        user_id=current_user.id, candidate_game_id=db_game.id
    ).delete(synchronize_session=False)
    db.query(WantedGame).filter_by(user_id=current_user.id, collection_game_id=db_game.id).update(
        {"collection_game_id": None, "status": "Wanted"}, synchronize_session=False,
    )
    # Existing ranking tables have restrictive game FKs. Remove this game's
    # placements before deleting the collection row; other games keep their order.
    db.query(models.GameRankingEntry).filter_by(game_id=db_game.id).delete(synchronize_session=False)
    db.query(models.GameTierListEntry).filter_by(game_id=db_game.id).delete(synchronize_session=False)
    db.delete(db_game)
    db.commit()
    return {"status": "ok"}

@router.post("/auto-fill")
def auto_fill_games(
    payload: schemas.AutoFillPayload,
    background_tasks: BackgroundTasks,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Session = Depends(database.get_db)
):
    background_tasks.add_task(process_auto_fill, payload.game_ids, payload.overwrite, current_user.id)
    return {"status": "started"}

@router.get("/auto-fill/status")
def get_auto_fill_status(current_user: Annotated[models.User, Depends(get_current_user)]):
    progress = auto_fill_progress.get(current_user.id)
    if progress:
        return progress
    return {"status": "idle"}
