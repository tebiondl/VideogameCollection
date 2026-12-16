from sqlalchemy import Column, Integer, String, Boolean, ForeignKey, Float, DateTime, Table, UniqueConstraint, event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session, column_property, relationship
from datetime import date, datetime
from .database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    avatar_url = Column(String, nullable=True) # E.g., URL or base64
    is_admin = Column(Boolean, nullable=False, default=False)

    videogames = relationship("Videogame", back_populates="owner")
    boardgames = relationship("Boardgame", back_populates="owner")
    boardgame_matches = relationship("BoardgameMatch", back_populates="owner", cascade="all, delete-orphan")
    boardgame_players = relationship("BoardgamePlayer", back_populates="owner", cascade="all, delete-orphan")

class Videogame(Base):
    __tablename__ = "videogames"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String, index=True, nullable=False)
    description = Column(String, nullable=True)
    comments = Column(String, nullable=True)
    image_url = Column(String, nullable=True)
    # 'Not Started', 'Playing', 'Finished', 'Viewed', 'Stopped', 'Infinite'.
    # Active history keeps the previous status at hand, so a switch to Stopped can be logged.
    status = column_property(Column(String, nullable=False, default="Not Started"), active_history=True)
    # When the game was last stopped (YYYY-MM-DD). Logged automatically on the switch to Stopped.
    stopped_date = column_property(Column(String, nullable=True), active_history=True)
    start_year = Column(Integer, nullable=True)  # First year played, used by Infinite games in Rewind.
    time_spent = Column(String, nullable=True) # DEPRECATED
    playtime_hours = Column(Float, nullable=True)
    playtime_mode = Column(String, nullable=False, default="user") # user | copies | combined
    mark = Column(Integer, nullable=True)  # 1 to 10 — Finished/Viewed/Stopped/Infinite
    hype = Column(Integer, nullable=True)  # 1 to 10 — anticipation for not-yet-played
    completion_date = Column(String, nullable=True) # string to support just '2024' or '2024-05'
    publication_year = Column(Integer, nullable=True)
    release_date = Column(String, nullable=True)
    igdb_id = Column(Integer, nullable=True, index=True)
    completion_percentage = Column(Integer, nullable=True)
    tags = Column(String, nullable=True) # JSON encoded string or comma separated
    dlcs = Column(String, nullable=True) # JSON array: [{name, state, standalone_game_id?}]
    is_dlc = Column(Boolean, nullable=False, default=False)
    parent_game_name = Column(String, nullable=True)
    # Kept as an application-level reference so the lightweight SQLite migration
    # can add it safely to existing installations.
    parent_game_id = Column(Integer, nullable=True, index=True)
    copies = Column(String, nullable=True) # JSON array of owned platform / format copies
    old_copies = Column(String, nullable=True) # JSON array of historical console / playtime records
    hidden = Column(Boolean, nullable=False, default=False)
    reviewed = Column(Boolean, nullable=False, default=False)
    play_next = Column(Boolean, nullable=False, default=False)
    merged_into_game_id = Column(Integer, nullable=True, index=True)
    user_modified_at = Column(DateTime, nullable=True)
    version = Column(Integer, nullable=False, default=1)

    owner = relationship("User", back_populates="videogames")


STOPPED_STATUS = "Stopped"


def _changed_value(history) -> bool:
    if not history.added:
        return False
    previous = history.deleted[0] if history.deleted else None
    return history.added[0] != previous


@event.listens_for(Session, "before_flush")
def _log_stopped_date(session, _flush_context, _instances):
    """Record the day a game is stopped, whatever path changed its status.

    A date sent together with the switch to Stopped wins over the automatic one,
    so the user can still type the real day they stopped playing.
    """
    today = date.today().isoformat()
    for game in [*session.new, *session.dirty]:
        if not isinstance(game, Videogame) or game.status != STOPPED_STATUS:
            continue
        state = sa_inspect(game)
        if state.pending:
            if not game.stopped_date:
                game.stopped_date = today
            continue
        status_history = state.attrs.status.history
        previous_status = status_history.deleted[0] if status_history.deleted else game.status
        if previous_status == STOPPED_STATUS:
            continue
        if not _changed_value(state.attrs.stopped_date.history):
            game.stopped_date = today


class GameRankingEntry(Base):
    __tablename__ = "game_ranking_entries"
    __table_args__ = (UniqueConstraint("user_id", "game_id", name="uq_game_ranking_user_game"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    game_id = Column(Integer, ForeignKey("videogames.id"), nullable=False, index=True)
    position = Column(Integer, nullable=False)
    newly_added = Column(Boolean, nullable=False, default=False)
    ranked_mark = Column(Integer, nullable=True)

class GameRankingSettings(Base):
    __tablename__ = "game_ranking_settings"

    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    games_per_row = Column(Integer, nullable=False, default=4)
    initialized = Column(Boolean, nullable=False, default=False)
    has_custom_order = Column(Boolean, nullable=False, default=False)

class GameTierList(Base):
    __tablename__ = "game_tier_lists"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    filters_json = Column(String, nullable=False, default="{}")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    entries = relationship("GameTierListEntry", back_populates="tier_list", cascade="all, delete-orphan")

class GameTierListEntry(Base):
    __tablename__ = "game_tier_list_entries"
    __table_args__ = (UniqueConstraint("tier_list_id", "game_id", name="uq_tier_list_game"),)

    id = Column(Integer, primary_key=True)
    tier_list_id = Column(Integer, ForeignKey("game_tier_lists.id"), nullable=False, index=True)
    game_id = Column(Integer, ForeignKey("videogames.id"), nullable=False, index=True)
    tier = Column(String, nullable=True)
    position = Column(Integer, nullable=False, default=0)
    deleted = Column(Boolean, nullable=False, default=False)
    tier_list = relationship("GameTierList", back_populates="entries")

class SmartImportSession(Base):
    __tablename__ = "smart_import_sessions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    status = Column(String, nullable=False, default="processing") # processing, pending_review, completed, failed
    created_at = Column(DateTime, default=datetime.utcnow)
    raw_ai_response = Column(String, nullable=True)
    
    items = relationship("SmartImportItem", back_populates="session", cascade="all, delete-orphan")

class SmartImportItem(Base):
    __tablename__ = "smart_import_items"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("smart_import_sessions.id"), nullable=False)
    review_status = Column(String, nullable=False, default="pending") # pending, accepted, rejected
    
    # Same fields as Videogame
    name = Column(String, nullable=False)
    description = Column(String, nullable=True)
    comments = Column(String, nullable=True)
    image_url = Column(String, nullable=True)
    status = Column(String, nullable=False, default="Not Started")
    start_year = Column(Integer, nullable=True)
    time_spent = Column(String, nullable=True) # DEPRECATED
    playtime_hours = Column(Float, nullable=True)
    mark = Column(Integer, nullable=True)
    hype = Column(Integer, nullable=True)
    completion_date = Column(String, nullable=True)
    publication_year = Column(Integer, nullable=True)
    completion_percentage = Column(Integer, nullable=True)
    tags = Column(String, nullable=True)
    dlcs = Column(String, nullable=True) # JSON array: [{name, state: not_owned|not_started|finished}]

    session = relationship("SmartImportSession", back_populates="items")

class Tag(Base):
    __tablename__ = "tags"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True) # Null means global default tag

class SavedFilter(Base):
    __tablename__ = "saved_filters"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String, nullable=False)
    filter_data = Column(String, nullable=False) # JSON blob of the filter state


class AppSetting(Base):
    __tablename__ = "app_settings"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String, unique=True, index=True, nullable=False)
    value = Column(String, nullable=False)

class Boardgame(Base):
    __tablename__ = "boardgames"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String, index=True, nullable=False)
    description = Column(String, nullable=True)
    comments = Column(String, nullable=True)
    image_url = Column(String, nullable=True)
    status = Column(String, nullable=False, default="Not Started")
    mark = Column(Integer, nullable=True)  # 1 to 10
    hype = Column(Integer, nullable=True)  # 1 to 10
    publication_year = Column(Integer, nullable=True)
    tags = Column(String, nullable=True)
    game_type = Column(String, nullable=True) # competitive, cooperative, solo (comma separated)
    bgg_link = Column(String, nullable=True)
    library_section = Column(String, nullable=False, default="owned") # wishlist | owned | external (played, not owned)
    bgg_id = Column(Integer, nullable=True)
    bgg_rank = Column(Integer, nullable=True)
    price = Column(Float, nullable=True)
    expansions = Column(String, nullable=True) # JSON array of manually entered expansion names
    is_expansion = Column(Boolean, nullable=False, default=False)
    parent_game_name = Column(String, nullable=True)

    owner = relationship("User", back_populates="boardgames")
    matches = relationship("BoardgameMatch", back_populates="boardgame", cascade="all, delete-orphan")


boardgame_match_players = Table(
    "boardgame_match_players",
    Base.metadata,
    Column("match_id", Integer, ForeignKey("boardgame_matches.id", ondelete="CASCADE"), primary_key=True),
    Column("player_id", Integer, ForeignKey("boardgame_players.id", ondelete="CASCADE"), primary_key=True),
)


class BoardgamePlayer(Base):
    __tablename__ = "boardgame_players"
    __table_args__ = (UniqueConstraint("user_id", "normalized_name", name="uq_boardgame_player_user_name"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    normalized_name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    owner = relationship("User", back_populates="boardgame_players")
    matches = relationship("BoardgameMatch", secondary=boardgame_match_players, back_populates="players")


class BoardgameMatch(Base):
    __tablename__ = "boardgame_matches"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    boardgame_id = Column(Integer, ForeignKey("boardgames.id"), nullable=False)
    played_with = Column(String, nullable=True) # JSON array of player names
    mode = Column(String, nullable=False) # cooperative | competitive | solo
    result = Column(String, nullable=True) # victory | defeat | winner | incomplete
    winner_name = Column(String, nullable=True)
    comments = Column(String, nullable=True)
    played_date = Column(String, nullable=True) # YYYY-MM-DD; legacy imports use an empty value when unknown
    import_key = Column(String, nullable=True, index=True) # Stable workbook row key for idempotent imports
    created_at = Column(DateTime, default=datetime.utcnow)

    owner = relationship("User", back_populates="boardgame_matches")
    boardgame = relationship("Boardgame", back_populates="matches")
    players = relationship("BoardgamePlayer", secondary=boardgame_match_players, back_populates="matches")

class BoardgameSmartImportSession(Base):
    __tablename__ = "boardgame_smart_import_sessions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    status = Column(String, nullable=False, default="processing")
    created_at = Column(DateTime, default=datetime.utcnow)
    raw_ai_response = Column(String, nullable=True)
    
    items = relationship("BoardgameSmartImportItem", back_populates="session", cascade="all, delete-orphan")

class BoardgameSmartImportItem(Base):
    __tablename__ = "boardgame_smart_import_items"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(Integer, ForeignKey("boardgame_smart_import_sessions.id"), nullable=False)
    review_status = Column(String, nullable=False, default="pending")
    
    name = Column(String, nullable=False)
    description = Column(String, nullable=True)
    comments = Column(String, nullable=True)
    image_url = Column(String, nullable=True)
    status = Column(String, nullable=False, default="Not Started")
    mark = Column(Integer, nullable=True)
    hype = Column(Integer, nullable=True)
    publication_year = Column(Integer, nullable=True)
    tags = Column(String, nullable=True)
    game_type = Column(String, nullable=True)
    bgg_link = Column(String, nullable=True)

    session = relationship("BoardgameSmartImportSession", back_populates="items")

class BoardgameTag(Base):
    __tablename__ = "boardgame_tags"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)

class BoardgameSavedFilter(Base):
    __tablename__ = "boardgame_saved_filters"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String, nullable=False)
    filter_data = Column(String, nullable=False)

