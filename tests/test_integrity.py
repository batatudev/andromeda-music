# tests/test_integrity.py
import os
os.environ["QT_API"] = "pyside6"
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import sys
import json
import sqlite3
import tempfile
import hashlib
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PySide6.QtWidgets import QApplication

app = QApplication.instance()
if not app:
    app = QApplication(["-platform", "offscreen"])

from core.models import MediaItem, Song, Album, Artist
from engine.queue_manager import QueueManager
from core.paths import PathsManager
from core.i18n import tr, _translator
from api_client import NavidromeClient
from engine.yt_resolver import YtErrorType, classify_yt_error
from core.network_monitor import NetworkMonitor
import utils

class IntegrityTestSuite:
    def __init__(self):
        self.passed = 0
        self.failed = 0
        self.errors = []

    def assert_true(self, condition, test_name):
        if condition:
            self.passed += 1
            print(f"  [PASS] {test_name}")
        else:
            self.failed += 1
            print(f"  [FAIL] {test_name}")
            self.errors.append(test_name)

    def assert_equal(self, actual, expected, test_name):
        if actual == expected:
            self.passed += 1
            print(f"  [PASS] {test_name}")
        else:
            self.failed += 1
            msg = f"{test_name} -> Oczekiwano: {expected}, Otrzymano: {actual}"
            print(f"  [FAIL] {msg}")
            self.errors.append(msg)

    def test_domain_models(self):
        print("\n--- 1. TEST MODELI DOMENOWYCH I WRAPPERÓW DTO ---")

        raw_song = {
            "id": "trk_101",
            "title": "Starlight",
            "artist": "Muse",
            "album": "Black Holes and Revelations",
            "albumId": "alb_55",
            "coverArt": "cov_99",
            "duration": 240,
            "comment": "Official video: https://www.youtube.com/watch?v=R8A0T_T9U-8",
            "starred": "2026-09-30T10:00:00Z"
        }

        song = Song(raw_song)

        self.assert_equal(song.item_id, "trk_101", "Model: mapowanie item_id")
        self.assert_equal(song.title, "Starlight", "Model: mapowanie title")
        self.assert_equal(song.artist, "Muse", "Model: mapowanie artist")
        self.assert_equal(song.album, "Black Holes and Revelations", "Model: mapowanie album")
        self.assert_equal(song.cover_id, "cov_99", "Model: priorytet cover_id")
        self.assert_equal(song.duration_sec, 240, "Model: duration_sec int cast")
        self.assert_true(song.is_starred, "Model: detekcja is_starred")

        song.set_starred(False)
        self.assert_true(not song.is_starred, "Model: zmiana set_starred(False)")
        song.set_starred(True)
        self.assert_true(song.is_starred, "Model: zmiana set_starred(True)")

        expected_yt = "https://www.youtube.com/watch?v=R8A0T_T9U-8"
        self.assert_equal(song.yt_link, expected_yt, "Model: ekstrakcja linku YouTube z pola comment")

        utils._set_yt_link_override("trk_101", "https://youtu.be/custom_override_id")
        self.assert_equal(song.yt_link, "https://youtu.be/custom_override_id", "Model: dynamiczny override linku YT")
        utils._set_yt_link_override("trk_101", None)
        self.assert_equal(song.yt_link, expected_yt, "Model: przywrócenie linku domyślnego po usunięciu override")

        album = Album({"id": "alb_1", "name": "Album Test", "song": [song]})
        self.assert_equal(album.title, "Album Test", "Model: Album fallback name do title")
        self.assert_equal(len(album.songs), 1, "Model: Album lista songs")

    def test_queue_manager_logic(self):
        print("\n--- 2. TEST SILNIKA KOLEJKI (QueueManager) ---")

        qm = QueueManager()
        s1 = Song({"id": "s1", "title": "Track 1"})
        s2 = Song({"id": "s2", "title": "Track 2"})
        s3 = Song({"id": "s3", "title": "Track 3"})
        s4 = Song({"id": "s4", "title": "Track 4"})

        qm.set_queue([s1, s2, s3, s4], start_idx=0)
        self.assert_equal(len(qm.queue), 4, "QueueManager: set_queue rozmiar")
        self.assert_equal(qm.current_song().item_id, "s1", "QueueManager: current_song indeks 0")
        self.assert_equal(qm.next_song_item().item_id, "s2", "QueueManager: next_song_item")

        advanced = qm.advance()
        self.assert_true(advanced and qm.idx == 1, "QueueManager: advance do indeksu 1")
        self.assert_equal(qm.current_song().item_id, "s2", "QueueManager: poprawność aktywnego utworu po advance")

        went_back = qm.previous()
        self.assert_true(went_back and qm.idx == 0, "QueueManager: previous do indeksu 0")

        qm.idx = 1
        qm.handle_drop(3, 0)
        self.assert_equal(qm.queue[0].item_id, "s4", "QueueManager: handle_drop przeniesienie s4 na początek")
        self.assert_equal(qm.current_song().item_id, "s2", "QueueManager: zachowanie śledzenia aktywnego utworu po Drag&Drop")

        qm.set_queue([s1, s2, s3, s4], start_idx=2)
        should_play, should_clear = qm.remove(0)
        self.assert_true(not should_play and not should_clear, "QueueManager: usunięcie utworu przed aktywnym nie zmienia odtwarzania")
        self.assert_equal(qm.idx, 1, "QueueManager: dekrementacja indeksu po usunięciu poprzednika")
        self.assert_equal(qm.current_song().item_id, "s3", "QueueManager: aktywny utwór nadal spójny")

        should_play, should_clear = qm.remove(1)
        self.assert_true(should_play and not should_clear, "QueueManager: usunięcie grającego utworu wymusza odtworzenie następcy")

        qm.set_queue([s1], start_idx=0)
        should_play, should_clear = qm.remove(0)
        self.assert_true(should_clear, "QueueManager: usunięcie jedynego utworu czyści kolejkę")

        qm.set_queue([s1, s2, s3, s4], start_idx=1)
        qm.shuffle()
        self.assert_equal(qm.idx, 0, "QueueManager: po shuffle grający utwór ma indeks 0")
        self.assert_equal(qm.current_song().item_id, "s2", "QueueManager: shuffle zachowuje grający utwór na początku")

        # Test nowych sygnałów inkrementalnych i set_active_index
        events = []
        qm2 = QueueManager()
        qm2.queue_reset.connect(lambda: events.append(("reset",)))
        qm2.song_added.connect(lambda s: events.append(("added", s.item_id)))
        qm2.song_moved.connect(lambda a, b: events.append(("moved", a, b)))
        qm2.song_removed.connect(lambda i: events.append(("removed", i)))
        qm2.queue_cleared.connect(lambda: events.append(("cleared",)))

        qm2.set_queue([s1, s2, s3, s4], start_idx=1)
        self.assert_equal(events[-1], ("reset",), "QueueManager: set_queue emituje queue_reset")

        events.clear()
        self.assert_true(qm2.set_active_index(2), "QueueManager: set_active_index ustawia poprawny indeks")
        self.assert_equal(qm2.idx, 2, "QueueManager: idx zaktualizowany przez set_active_index")
        self.assert_equal(events, [], "QueueManager: set_active_index nie emituje przebudowy kolejki")
        self.assert_true(not qm2.set_active_index(99), "QueueManager: set_active_index odrzuca indeks spoza zakresu")

        qm2.handle_drop(3, 0)
        self.assert_equal(events[-1], ("moved", 3, 0), "QueueManager: handle_drop w górę emituje song_moved(3, 0)")
        self.assert_equal(qm2.idx, 3, "QueueManager: śledzenie idx po przesunięciu przed aktywny")

        qm2.handle_drop(0, 2)
        self.assert_equal(events[-1], ("moved", 0, 2), "QueueManager: handle_drop w dół emituje song_moved(0, 2)")

        qm2.play_next(0)
        self.assert_equal(events[-1], ("moved", 0, 3), "QueueManager: play_next emituje song_moved z finalnym indeksem")

        qm2.add(s1)
        self.assert_equal(events[-1], ("added", "s1"), "QueueManager: add emituje song_added")

        qm2.remove(0)
        self.assert_equal(events[-1], ("removed", 0), "QueueManager: remove emituje song_removed")

        # Śledzenie tożsamości przy duplikatach DTO w kolejce
        dup_a = Song({"id": "same_id", "title": "Dup"})
        dup_b = Song({"id": "same_id", "title": "Dup"})
        qm_dup = QueueManager()
        qm_dup.set_queue([dup_a, s2, dup_b], start_idx=2)
        qm_dup.handle_drop(0, 1)
        self.assert_equal(qm_dup.idx, 2, "QueueManager: zachowanie tożsamości aktywnego duplikatu po drop")

    def test_now_playing_incremental_queue_ui(self):
        print("\n--- 2B. TEST INKREMENTALNEGO UI KOLEJKI (NowPlayingWidget) ---")
        from ui.theme_manager import theme_manager
        theme_manager.reload_theme()
        from views.view_now_playing import NowPlayingWidget
        from ui.components import SongItem

        w = NowPlayingWidget()
        w.resize(1000, 700)
        w.show()
        app.processEvents()

        played_indices = []
        removed_indices = []
        play_next_indices = []
        handlers = {
            "play": lambda idx: played_indices.append(idx),
            "remove": lambda idx: removed_indices.append(idx),
            "play_next": lambda idx: play_next_indices.append(idx),
        }

        songs = [Song({"id": f"nq_{i}", "title": f"Track {i}", "artist": "Artist"}) for i in range(40)]
        w.update_queue(songs, 5, handlers, None, None)
        while w._queue_building:
            app.processEvents()

        self.assert_equal(w.queue_layout.count(), 40, "NowPlayingWidget: chunked update_queue utworzył 40 wierszy")

        # Zachowujemy referencję do przenoszonego widżetu, aby potwierdzić brak przebudowy
        moved_widget = w.queue_layout.itemAt(10).widget()
        ok_move = w.move_queue_item(10, 2, 5)
        self.assert_true(ok_move, "NowPlayingWidget: move_queue_item w górę zwrócił True")
        self.assert_true(
            w.queue_layout.itemAt(2).widget() is moved_widget,
            "NowPlayingWidget: przeniesiono dokładnie ten sam widżet SongItem bez przebudowy"
        )
        self.assert_equal(moved_widget.queue_index, 2, "NowPlayingWidget: zaktualizowany queue_index po move w górę")
        self.assert_equal(
            w.queue_layout.itemAt(5).widget().property("active"),
            "true",
            "NowPlayingWidget: aktywny wiersz podświetlony na nowym indeksie"
        )

        # Kliknięcie i przyciski przeniesionego widżetu muszą używać aktualnego queue_index (2)
        moved_widget.clicked.emit(moved_widget.song)
        moved_widget.play_next_clicked.emit(moved_widget.song)
        moved_widget.remove_clicked.emit(moved_widget.song)
        self.assert_equal(played_indices[-1], 2, "NowPlayingWidget: clicked używa dynamicznego queue_index po przesunięciu")
        self.assert_equal(play_next_indices[-1], 2, "NowPlayingWidget: play_next używa dynamicznego queue_index")
        self.assert_equal(removed_indices[-1], 2, "NowPlayingWidget: remove używa dynamicznego queue_index")

        # Przesunięcie w dół przez aktywny element (indeks 2 -> 8, aktywny był na 5, przesuwa się na 4)
        ok_move_down = w.move_queue_item(2, 8, 4)
        self.assert_true(ok_move_down, "NowPlayingWidget: move_queue_item w dół zwrócił True")
        self.assert_equal(moved_widget.queue_index, 8, "NowPlayingWidget: queue_index po move w dół")
        self.assert_equal(
            w.queue_layout.itemAt(4).widget().property("active"),
            "true",
            "NowPlayingWidget: poprawny active po przesunięciu przez aktywny element"
        )

        # Usunięcie i dodanie pojedynczego elementu
        ok_rem = w.remove_queue_item(0, 3)
        self.assert_true(ok_rem and w.queue_layout.count() == 39, "NowPlayingWidget: remove_queue_item usunął dokładnie 1 element")
        self.assert_equal(moved_widget.queue_index, 7, "NowPlayingWidget: reindeksacja po remove_queue_item")

        extra_song = Song({"id": "nq_extra", "title": "Extra"})
        ok_add = w.append_queue_item(extra_song, 3, handlers, None, None)
        self.assert_true(ok_add and w.queue_layout.count() == 40, "NowPlayingWidget: append_queue_item dodał 1 element")
        self.assert_equal(w.queue_layout.itemAt(39).widget().queue_index, 39, "NowPlayingWidget: indeks dodanego elementu")

        # Test leniwego budowania kolejki gdy widok jest ukryty
        w.hide()
        app.processEvents()
        w.update_queue(songs[:10], 1, handlers, None, None)
        self.assert_equal(w.queue_layout.count(), 0, "NowPlayingWidget: ukryty widok odkłada budowanie widżetów")
        w.sync_active_index(4)
        w.show()
        while w._queue_building or w._pending_queue_data is not None:
            app.processEvents()
        self.assert_equal(w.queue_layout.count(), 10, "NowPlayingWidget: showEvent buduje odłożoną kolejkę")
        self.assert_equal(
            w.queue_layout.itemAt(4).widget().property("active"),
            "true",
            "NowPlayingWidget: odłożona kolejka uwzględnia zaktualizowany active_idx"
        )

        w.hide()
        w.deleteLater()
        app.processEvents()

    def test_database_and_wal_mode(self):
        print("\n--- 3. TEST POŁĄCZEŃ SQLITE I TRYBU WAL (PathsManager) ---")

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_db_path = tmp.name

        try:
            PathsManager.enable_wal_mode(tmp_db_path)
            conn = PathsManager.get_db_connection(tmp_db_path)
            cursor = conn.cursor()

            cursor.execute("PRAGMA journal_mode")
            journal_mode = cursor.fetchone()[0].upper()
            self.assert_equal(journal_mode, "WAL", "SQLite: włączenie trwałego trybu WAL")

            cursor.execute("PRAGMA busy_timeout")
            busy_timeout = cursor.fetchone()[0]
            self.assert_equal(busy_timeout, 5000, "SQLite: pragma busy_timeout = 5000ms")

            cursor.execute("PRAGMA synchronous")
            sync_mode = cursor.fetchone()[0]
            self.assert_equal(sync_mode, 1, "SQLite: pragma synchronous = 1 (NORMAL)")

            cursor.execute('''
                CREATE TABLE IF NOT EXISTS downloads (
                    item_id TEXT PRIMARY KEY,
                    title TEXT,
                    status TEXT,
                    added_at INTEGER,
                    file_size INTEGER
                )
            ''')
            cursor.execute(
                "INSERT INTO downloads VALUES (?, ?, ?, ?, ?)",
                ("id_001", "Song Test", "COMPLETED", 1000, 5000000)
            )
            conn.commit()

            cursor.execute("SELECT title, file_size FROM downloads WHERE item_id = ?", ("id_001",))
            row = cursor.fetchone()
            self.assert_equal(row, ("Song Test", 5000000), "SQLite: integralność zapisu i odczytu danych")

            conn.close()
        finally:
            if os.path.exists(tmp_db_path):
                os.remove(tmp_db_path)
            wal_file = f"{tmp_db_path}-wal"
            shm_file = f"{tmp_db_path}-shm"
            if os.path.exists(wal_file):
                os.remove(wal_file)
            if os.path.exists(shm_file):
                os.remove(shm_file)

    def test_i18n_symmetry_and_fallbacks(self):
        print("\n--- 4. TEST SPÓJNOŚCI SŁOWNIKÓW I18N (PL vs EN) ---")

        pl_path = ROOT_DIR / "lang" / "pl.json"
        en_path = ROOT_DIR / "lang" / "en.json"

        self.assert_true(pl_path.exists(), "i18n: istnienie pliku pl.json")
        self.assert_true(en_path.exists(), "i18n: istnienie pliku en.json")

        with open(pl_path, "r", encoding="utf-8") as f:
            pl_dict = json.load(f)

        with open(en_path, "r", encoding="utf-8") as f:
            en_dict = json.load(f)

        pl_keys = set(pl_dict.keys())
        en_keys = set(en_dict.keys())

        missing_in_en = pl_keys - en_keys
        missing_in_pl = en_keys - pl_keys

        self.assert_equal(missing_in_en, set(), "i18n: brakujące klucze w en.json względem pl.json")
        self.assert_equal(missing_in_pl, set(), "i18n: brakujące klucze w pl.json względem en.json")

        empty_pl = [k for k, v in pl_dict.items() if not str(v).strip()]
        empty_en = [k for k, v in en_dict.items() if not str(v).strip()]

        self.assert_equal(empty_pl, [], "i18n: brak pustych wartości w pl.json")
        self.assert_equal(empty_en, [], "i18n: brak pustych wartości w en.json")

        _translator.load_language("pl")
        self.assert_equal(tr("player.play", "Fallback"), pl_dict.get("player.play"), "i18n: translacja klucza w języku PL")
        self.assert_equal(tr("non.existent.key.xyz", "AwaryjnyTekst"), "AwaryjnyTekst", "i18n: poprawność fallbacku dla nieistniejącego klucza")

    def test_subsonic_auth_protocol(self):
        print("\n--- 5. TEST PROTOKOŁU AUTORYZACJI SUBSONIC (MD5 SALT+TOKEN) ---")

        client = NavidromeClient("http://localhost:4533", "testuser", "securepass123")
        params = client._get_auth_params()

        self.assert_equal(params.get("u"), "testuser", "Subsonic API: parametr 'u' (login)")
        self.assert_equal(params.get("f"), "json", "Subsonic API: format odpowiedzi JSON")
        self.assert_equal(params.get("v"), "1.16.1", "Subsonic API: wersja API 1.16.1")

        salt = params.get("s")
        token = params.get("t")

        self.assert_true(bool(salt and len(salt) == 6), "Subsonic API: sól 's' o długości 6 znaków")

        expected_token = hashlib.md5(("securepass123" + salt).encode("utf-8")).hexdigest()
        self.assert_equal(token, expected_token, "Subsonic API: token 't' zgodny ze standardem md5(password + salt)")

    def test_yt_error_classifier(self):
        print("\n--- 6. TEST PRECYZYJNEGO KLASYFIKATORA BŁĘDÓW YOUTUBE ---")

        self.assert_equal(
            classify_yt_error("ERROR: 'not_a_real_url' is not a valid URL. Set --default-search 'gvsearch' to search."),
            YtErrorType.INVALID_LINK,
            "YtClassifier: wykrywanie nieprawidłowego formatu URL (INVALID_LINK)"
        )
        self.assert_equal(
            classify_yt_error("HTTP Error 429: Too Many Requests"),
            YtErrorType.RATE_LIMIT,
            "YtClassifier: wykrywanie błędu HTTP 429 (Rate Limit)"
        )
        self.assert_equal(
            classify_yt_error("ERROR: Sign in to confirm you're not a bot. This helps protect our community."),
            YtErrorType.BOT_CHECK,
            "YtClassifier: wykrywanie weryfikacji bota (BotGuard / Cloudflare)"
        )
        self.assert_equal(
            classify_yt_error("ERROR: [youtube] 00000000000: This video is unavailable"),
            YtErrorType.BLOCKED_OR_REMOVED,
            "YtClassifier: wykrywanie wideo niedostępnego ('This video is unavailable')"
        )
        self.assert_equal(
            classify_yt_error("ERROR: [youtube] Video unavailable. This video is private."),
            YtErrorType.BLOCKED_OR_REMOVED,
            "YtClassifier: wykrywanie wideo prywatnego / zablokowanego"
        )
        self.assert_equal(
            classify_yt_error("ERROR: Sign in to confirm your age. This video may be inappropriate for some users."),
            YtErrorType.AGE_RESTRICTED,
            "YtClassifier: wykrywanie ograniczenia wiekowego (AGE_RESTRICTED)"
        )
        self.assert_equal(
            classify_yt_error("urllib.error.URLError: <urlopen error timed out>"),
            YtErrorType.NETWORK_TIMEOUT,
            "YtClassifier: wykrywanie przekroczenia limitu czasu sieci (Timeout)"
        )
        self.assert_equal(
            classify_yt_error("Some completely unexpected generic exception"),
            YtErrorType.UNKNOWN,
            "YtClassifier: poprawny fallback dla nieznanych błędów"
        )

    def test_network_monitor_port_and_state(self):
        print("\n--- 7. TEST MONITOROWANIA SIECI I DETEKCJI PORTÓW ---")

        nm = NetworkMonitor("http://localhost:4533")
        self.assert_true(nm.is_online, "NetworkMonitor: optymistyczny start is_online = True")
        self.assert_true(nm.is_server_alive, "NetworkMonitor: optymistyczny start is_server_alive = True")

        # Port HTTPS standardowy (None w urlparse -> 443)
        h, p = nm._extract_host_and_port("https://demo.navidrome.org")
        self.assert_equal(h, "demo.navidrome.org", "NetworkMonitor: hostname dla https")
        self.assert_equal(p, 443, "NetworkMonitor: domyślny port HTTPS to 443")

        # Port HTTP standardowy (None w urlparse -> 80)
        h, p = nm._extract_host_and_port("http://music.lan")
        self.assert_equal(h, "music.lan", "NetworkMonitor: hostname dla http")
        self.assert_equal(p, 80, "NetworkMonitor: domyślny port HTTP to 80")

        # Port niestandardowy w URL
        h, p = nm._extract_host_and_port("http://192.168.1.100:4533")
        self.assert_equal(h, "192.168.1.100", "NetworkMonitor: IP host")
        self.assert_equal(p, 4533, "NetworkMonitor: poprawny odczyt niestandardowego portu 4533")

    def test_mpris_compliance_and_types(self):
        print("\n--- 8. TEST SPECYFIKACJI I TYPÓW D-BUS MPRIS v2.2 ---")

        try:
            from mpris_adapter import MprisPlayer, MprisSignals, MprisService, HAS_MPRIS
            from gi.repository import GLib
        except ImportError:
            print("  [POMIJAM] Brak bibliotek pydbus/gi w środowisku testowym.")
            return

        signals = MprisSignals()
        player = MprisPlayer(signals)

        # Właściwości bazowe
        self.assert_equal(player.CanQuit, True, "MPRIS: właściwość CanQuit = True")
        self.assert_equal(player.CanRaise, True, "MPRIS: właściwość CanRaise = True")
        self.assert_equal(player.CanControl, True, "MPRIS: właściwość CanControl = True")

        # Głośność w zakresie 0.0 - 1.0 (double)
        self.assert_true(0.0 <= player.Volume <= 1.0, "MPRIS: domyślna głośność Volume w przedziale [0.0, 1.0]")

        # Budowanie metadanych dla utworu
        class MockEngine:
            queue = []
            client = None
            queue_mgr = None

        mpris_service = MprisService.__new__(MprisService)
        mpris_service.engine = MockEngine()

        test_song = Song({
            "id": "trk_abc-123.xyz",
            "title": "Test Title",
            "artist": "Test Artist",
            "album": "Test Album",
            "duration": 185
        })

        meta = mpris_service._build_metadata(test_song)

        # Weryfikacja typu trackid (musi być ObjectPath 'o')
        self.assert_true("mpris:trackid" in meta, "MPRIS: obecność klucza mpris:trackid")
        trackid_variant = meta["mpris:trackid"]
        self.assert_equal(trackid_variant.get_type_string(), "o", "MPRIS: mpris:trackid ma poprawny typ D-Bus 'o' (ObjectPath)")
        trackid_str = trackid_variant.get_string()
        self.assert_true(trackid_str.startswith("/org/mpris/MediaPlayer2/Track/"), "MPRIS: ścieżka zaczyna się od /")

        # D-Bus ObjectPath może zawierać wyłącznie znaki alfanumeryczne i podkreślenia
        path_suffix = trackid_str.replace("/org/mpris/MediaPlayer2/Track/", "")
        import re
        self.assert_true(bool(re.match(r'^[a-zA-Z0-9_]+$', path_suffix)), "MPRIS: czysta ścieżka ObjectPath bez znaków zakazanych")

        # Weryfikacja czasu trwania w mikrosekundach (typ 'x')
        length_variant = meta.get("mpris:length")
        self.assert_true(length_variant is not None, "MPRIS: obecność mpris:length")
        self.assert_equal(length_variant.get_type_string(), "x", "MPRIS: mpris:length ma typ D-Bus 'x' (int64)")
        self.assert_equal(length_variant.get_int64(), 185000000, "MPRIS: poprawny przelicznik sekund na mikrosekundy")

        # Weryfikacja artysty jako tablicy ciągów (typ 'as')
        artist_variant = meta.get("xesam:artist")
        self.assert_true(artist_variant is not None, "MPRIS: obecność xesam:artist")
        self.assert_equal(artist_variant.get_type_string(), "as", "MPRIS: xesam:artist ma rygorystyczny typ 'as' (Array of Strings)")

    def run_all(self):
        print("================================================================")
        print("     ANDROMEDA MUSIC — PAKIET TESTÓW INTEGRALNOŚCI (v14.26+)     ")
        print("================================================================")

        self.test_domain_models()
        self.test_queue_manager_logic()
        self.test_now_playing_incremental_queue_ui()
        self.test_database_and_wal_mode()
        self.test_i18n_symmetry_and_fallbacks()
        self.test_subsonic_auth_protocol()
        self.test_yt_error_classifier()
        self.test_network_monitor_port_and_state()
        self.test_mpris_compliance_and_types()

        print("\n================================================================")
        print(f" WYNIKI: Wszystkich testów: {self.passed + self.failed} | Zaliczono: {self.passed} | Błędy: {self.failed}")
        print("================================================================")

        if self.failed > 0:
            print("\nBŁĘDY DO POPRAWY:")
            for err in self.errors:
                print(f"  - {err}")
            return 1
        return 0

if __name__ == "__main__":
    suite = IntegrityTestSuite()
    sys.exit(suite.run_all())