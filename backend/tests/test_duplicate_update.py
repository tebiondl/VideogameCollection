"""Duplicate update choices use authoritative copies and retain their identities."""
import json
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import discovery_models  # noqa: F401 - register related tables
from backend.app.database import Base, get_db
from backend.app.discovery_models import OwnedCopy, SteamCopyTrash
from backend.app.models import User, Videogame
from backend.app.routers import videogames_router


class DuplicateUpdateTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, expire_on_commit=False)()
        self.user = User(username="owner", hashed_password="unused")
        self.db.add(self.user)
        self.db.flush()
        # Deliberately stale JSON: duplicate matching must read the actual copy rows.
        self.game = Videogame(user_id=self.user.id, name="Test Game", copies=None)
        self.db.add(self.game)
        self.db.flush()
        self.db.add(OwnedCopy(
            user_id=self.user.id, collection_game_id=self.game.id, copy_id="steam:42",
            steam_appid=42, name="Original Steam edition", platform="PC", format="Digital",
            source="Steam", store_url="https://store.steampowered.com/app/42/",
            playtime_hours=123.5, price=19.99, currency="EUR", position=0,
        ))
        self.db.commit()
        app = FastAPI()
        app.include_router(videogames_router.router)
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[videogames_router.get_current_user] = lambda: self.user
        self.client = TestClient(app)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)
        self.addCleanup(self.client.close)

    def match(self):
        response = self.client.post("/api/videogames/check-similar", json={"name": "Test Game"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()[0]

    def update(self, match, copies):
        return self.client.put(f"/api/videogames/{self.game.id}", json={
            "name": "Test Game", "comments": "Updated metadata", "version": match["version"],
            "copies": json.dumps(copies) if copies else None,
        })

    def test_similar_games_include_authoritative_copies_even_when_json_is_stale(self):
        match = self.match()
        [copy] = json.loads(match["copies"])
        self.assertEqual((copy["id"], copy["steam_appid"], copy["playtime_hours"]), ("steam:42", 42, 123.5))
        self.assertEqual(copy["price"], 19.99)
        self.assertEqual(copy["store_url"], "https://store.steampowered.com/app/42/")

    def test_update_keeps_selected_steam_copy_and_new_physical_copy(self):
        match = self.match()
        [steam] = json.loads(match["copies"])
        physical = {"id": "switch", "platform": "Nintendo Switch", "format": "Physical", "source": "Retail", "region": "Spain", "price": 35}
        response = self.update(match, [steam, physical])
        self.assertEqual(response.status_code, 200, response.text)
        self.db.expire_all()
        saved = self.client.get("/api/videogames/").json()[0]
        copies = {copy["id"]: copy for copy in json.loads(saved["copies"])}
        self.assertEqual(set(copies), {"steam:42", "switch"})
        for field in ("steam_appid", "playtime_hours", "price", "currency", "name", "store_url"):
            self.assertEqual(copies["steam:42"][field], steam[field])
        self.assertEqual(copies["switch"]["region"], "Spain")
        self.assertEqual(self.db.query(SteamCopyTrash).count(), 0)
        self.assertEqual(saved["comments"], "Updated metadata")

    def test_update_without_new_copies_retains_the_selected_existing_copy(self):
        match = self.match()
        response = self.update(match, json.loads(match["copies"]))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(json.loads(response.json()["copies"])[0]["id"], "steam:42")
        self.assertEqual(self.db.query(SteamCopyTrash).count(), 0)

    def test_explicitly_deselecting_a_steam_copy_removes_only_that_copy(self):
        match = self.match()
        physical = {"id": "switch", "platform": "Nintendo Switch", "format": "Physical"}
        response = self.update(match, [physical])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([copy["id"] for copy in json.loads(response.json()["copies"])], ["switch"])
        self.assertEqual(self.db.query(SteamCopyTrash).one().steam_appid, 42)

    def test_updates_after_the_copy_picker_opened_are_rejected_without_removing_copies(self):
        match = self.match()
        self.game.version += 1
        self.db.commit()
        response = self.update(match, [])
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.db.query(OwnedCopy).one().copy_id, "steam:42")
