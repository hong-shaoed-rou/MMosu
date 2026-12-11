import sqlite3
from collections import defaultdict
from requests.exceptions import RequestException, HTTPError
import os
import osu
import datetime
from tabulate import tabulate
from zoneinfo import ZoneInfo
import display_table
from dotenv import find_dotenv, load_dotenv

## Invariants
est = ZoneInfo("America/New_York")
competition_start = datetime.datetime(2026, 12, 12, 0, 0, 0, tzinfo=est).astimezone(datetime.timezone.utc)
competition_end = datetime.datetime(2027, 1, 11, 23, 59, 59, 999999, tzinfo=est).astimezone(datetime.timezone.utc)


class ScoreFilter:
    ## interface with a set of rules regarding what kinds of maps can be submitted
    hd_mask = 1 << 3 # used for HD_preference normalization

    def __init__(self, db_name):
        
        self.db_name = db_name


        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()

            ## 31-bit bitwise flag representing all possible mod combinations allowed in osu 
            ## (overkill for this but used to match osu.py's mod-storing system)
            ## normed mods is the converted bitwise flag with hd enabled if hd_pref is on
            cur.execute("""
                CREATE TABLE IF NOT EXISTS filters (
                    beatmap_id INTEGER NOT NULL,
                    beatmap TEXT NOT NULL,
                    hd_pref INTEGER NOT NULL CHECK(hd_pref = 0 OR hd_pref = 1),
                    normed_mods INTEGER NOT NULL CHECK (normed_mods >= 0 AND normed_mods < (1 << 31)),
                    opens_at TEXT NOT NULL,
                    closes_at TEXT NOT NULL,
                    points INT NOT NULL,
                    pool_order INT NOT NULL,

                    CHECK (opens_at < closes_at),
                    CHECK (hd_pref = 0 OR (normed_mods & (1 << 3)) != 0),
                    PRIMARY KEY (beatmap_id)
                );
            """)

            cur.execute("""CREATE INDEX IF NOT EXISTS display_order ON filters (points ASC, pool_order)""")

    def norm_mods(self, mods:int, hd_pref:bool):
        if hd_pref:
            return mods | ScoreFilter.hd_mask
        else:
            return mods
    
    def create_bounty(self, beatmap_id:int, beatmap:str, hd_pref:bool, mods:int, 
                    start_time:datetime.datetime, end_time:datetime.datetime, points:int, pool_order:int) -> bool:

        try:
            normed_mods = self.norm_mods(mods, hd_pref)

            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()
                cur.execute("""
                    INSERT INTO filters (
                        beatmap_id,
                        beatmap,
                        hd_pref,
                        normed_mods,
                        opens_at,
                        closes_at,
                        points,
                        pool_order
                    )
                    VALUES (?,?,?,?,?,?,?,?);
                """, (beatmap_id, beatmap, hd_pref, normed_mods, start_time, end_time, points, pool_order))
                
                print(f"Sucessfully added bounty {beatmap_id}")
                ## make sure that beatmap meta_data is also added, currently decoupled
                return True

        except sqlite3.IntegrityError as error:
            print(f"Could not add bounty: {error}")
            return False

    def remove_bounty(self, beatmap_id: int) -> bool:
        try:
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()

                cur.execute("""
                    DELETE FROM filters WHERE beatmap_id = ?;
                """, (beatmap_id,))

                if cur.rowcount == 0:
                    print(f"No bounty found for beatmap {beatmap_id}")
                    return False

                cur.execute("""
                    DELETE FROM scores
                    WHERE beatmap_id = ?
                """, (beatmap_id,))
                
                print(f"Successfully removed beatmap {beatmap_id}")
                return True

        except sqlite3.Error as error:
            print(f"Could not remove bounty: {error}")
            return False


    def clear_bounties(self) -> bool:
        try:            
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()
                cur.execute("""DELETE FROM filters""")
                print("cleared filters")
                return True

        except sqlite3.IntegrityError as error:
            print(f"Could not clear all filters: {error}")
            return False
    
    def get_bounties(self):
        try:
            with sqlite3.connect(self.db_name) as connection:
                return connection.execute("""
                    SELECT * FROM filters
                    ORDER BY points ASC, pool_order ASC;
                """).fetchall()

        except sqlite3.Error as error:
            print(f"Could not get a list of bounties: {error}")
            return False


    def check_score(self, score_object: osu.objects.SoloScore, submission_time:datetime.datetime) -> str:
        if score_object.legacy_score_id is None:
            print("Lazer scores are not allowed, returning False")
            return "lazer"

        if score_object.beatmap_id is None:
            print("Score object has no beatmap_id, returning False")
            return "beatmap_error"

        if not score_object.passed:
            print("Player did not pass in this submission, returning False")
            return "not_passed"
    
        beatmap_id = score_object.beatmap_id
        mods = [mod.mod.value for mod in score_object.mods if mod.mod.value != "CL"]

        # if empty list, need to convert to no mod int value AKA 0
        try:
            mods_int = int(osu.enums.Mods.parse_any_list(mods)) if mods else 0

        except (KeyError, ValueError, TypeError, IndexError):
            print(f"Unsupported mods: {mods}")
            return "mods_error"

        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()
            res = cur.execute("""SELECT 1 FROM filters WHERE beatmap_id = ?""",(beatmap_id,)).fetchone()
            
            if res is not None:
                conditions = cur.execute("""SELECT normed_mods, hd_pref, opens_at, closes_at FROM filters WHERE beatmap_id = ?""",(beatmap_id,)).fetchall()[0]

                submission_normed_mods = self.norm_mods(mods_int, conditions[1])

                condition_normed_mods, opens_at, closes_at = conditions[0], conditions[2], conditions[3]
                now = datetime.datetime.now(datetime.timezone.utc)
                opens_at = datetime.datetime.fromisoformat(opens_at)
                closes_at = datetime.datetime.fromisoformat(closes_at)

                if (opens_at > submission_time):
                    print(f"submission was outside the possible submission times: Opens at {opens_at}. Closes at {closes_at}. Submission time was {submission_time}")
                    return "pre_comp_submission"

                if (now > closes_at):
                    print("attempted to submit a map outside of the competition deadline")
                    return "comp_over"

                if condition_normed_mods != submission_normed_mods:
                    print(f"mods were different from the requirement: requies, {condition_normed_mods}, recieved {submission_normed_mods}")
                    return "incorrect_mods"

                print("Score is valid! Returning True")
                return "valid"
                
            else:
                print("No bounty with that beatmap_id, returning False")
                return "wrong_map"
        

class UserDB:
    def __init__(self, db_name, osu_client: osu.Client, autofill=True):
        self.db_name = db_name
        self.client = osu_client


        with sqlite3.connect(self.db_name) as connection:
            connection.execute("PRAGMA journal_mode = WAL;")
            cur = connection.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    discord_id INTEGER PRIMARY KEY,
                    osu_id INTEGER NOT NULL UNIQUE,
                    osu_username TEXT NOT NULL,
                    team TEXT NOT NULL
                );
            """)

    def remove_user(self, discord_id):
        try:
            d_id = int(discord_id)

        except (ValueError, TypeError) as error:
            print(f"Invalid Discord ID: {error}")
            return "invalid_input"

        try:
            with sqlite3.connect(self.db_name) as connection:
                connection.execute("PRAGMA foreign_keys = ON;")
                cur = connection.cursor()

                cur.execute("""
                    DELETE FROM scores
                    WHERE user_id = (
                        SELECT osu_id FROM users
                        WHERE discord_id = ?
                    );
                """, (d_id,))

                cur.execute("""
                    DELETE FROM users WHERE discord_id = ?;
                """, (d_id,))

                if cur.rowcount == 0:
                    return "invalid_player"

            return "player_unlinked"

        except sqlite3.Error as error:
            print(f"Could not unlink user: {error}")
            return "internal_failed"
        
    def get_username_from_osu_id(self, osu_id:str):
        try:            
            o_id = int(osu_id)
        except TypeError as error:
            print(f" {error}: Invalid input for osu! ID. Username could not be retrieved.")
            return "invalid_input"

        try:
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()
                res = cur.execute("""SELECT osu_username FROM users WHERE osu_id = ?""",(o_id,)).fetchone()

                if res is None:
                    print("No linked user with that osu_id")
                    return "no_linked_user"

                return res[0]

        except sqlite3.Error as error:
                print(f"Getting username from database operation failed: {error}")
                return "failed"

            
    def add_user(self, discord_id:str, osu_id:str, team="teamless"):
        try:            
            
            d_id = int(discord_id)
            o_id = int(osu_id)

        except ValueError as error:
            print(f" {error}: Invalid inputs for Discord ID, osu! ID, or Team. User could not be added, please try again.")
            return "invalid_input"

        try:
            user = self.client.get_user(o_id)

            if user.is_restricted:
                return "restricted"
            osu_username = user.username

        except HTTPError as error:
            ## To prevent calling a non-existant attribute
            if error.response is not None:
                if error.response.status_code == 404:
                    return "not_found"

            print(f"osu! API error: {error}")
            return "api_error"

        except RequestException as error:
            print(f"osu! connection error: {error}")
            return "api_error"

        try:
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()

                cur.execute("""
                    INSERT INTO users (
                        discord_id, osu_id, osu_username, team
                    )
                    VALUES (?, ?, ?, ?);
                """, (d_id, o_id, osu_username, team))

                return "success"

        except sqlite3.IntegrityError as error:
                print(f"Could not add user: {error}")
                return "already_linked"

        except sqlite3.Error as error:
                print(f"Database error: {error}")
                return "internal_failed"

    def __str__(self):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()
            results = cur.execute("SELECT * FROM users;")

            return_str = ""
            for row in results.fetchall():
                return_str += f"discord_id: {row[0]}, osu_id: {row[1]}, osu_username: {row[2]}, team: {row[3]}\n"

            return return_str
            
    def delete_table(self):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()
            cur.execute("DROP TABLE IF EXISTS users;")

    def clear_user_records(self):
        try:
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()
                cur.execute("""DELETE FROM users""")
                return True
                    
        except sqlite3.InternalError as error:
            print(f"Could not clear user database: {error}")
            return False

    def get_total_playeres(self):
        try:
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()
                return cur.execute("""SELECT COUNT(*) FROM users""").fetchone()[0]

        except sqlite3.InternalError as error:
            print(f"Could not get total users: {error}")
            return False
                

    
    def get_osu_id(self, discord_id):
        try:
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()
                res = cur.execute(
                    "SELECT osu_id FROM users WHERE discord_id = ?;",
                    (int(discord_id),)
                )
                row = res.fetchone()
                if row is None:
                    return None

                return row[0]
            
        except sqlite3.Error as error:
            print(f"Could not get osu_id from discord_id: {error}")
            return "internal_error"

class OsuScoreDB:
    def __init__(self, db_name, osu_client: osu.Client, autofill=True, max_counting_scores=100):
        self.db_name = db_name
        self.client = osu_client
        self.autofill = autofill
        self.max_counting_scores = max_counting_scores

        with sqlite3.connect(self.db_name) as connection:
            connection.execute("PRAGMA foreign_keys = ON;")
            cur = connection.cursor()

            cur.execute("""
                CREATE TABLE IF NOT EXISTS scores (
                    user_id INTEGER NOT NULL,
                    beatmap_id INTEGER NOT NULL,
                    score_id INTEGER NOT NULL,
                    team TEXT,

                    beatmap TEXT NOT NULL,    
                    username TEXT NOT NULL,
                    
                    play_max_combo INTEGER NOT NULL,
                    beatmap_max_combo INTEGER,
                    
                    score INTEGER NOT NULL,
                    pp REAL NOT NULL,
                    accuracy REAL NOT NULL,
                    mods INTEGER NOT NULL,
                    miss_count INT NOT NULL,
                    
                    counting INTEGER NOT NULL CHECK(counting = 0 OR counting = 1) DEFAULT 0,
                    submitted_at TEXT NOT NULL,

                    PRIMARY KEY (user_id, beatmap_id),
                    FOREIGN KEY (user_id) REFERENCES users(osu_id)
                );
            """)

            # score_id is an osu! score's unique identifier.
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_score_id
                ON scores (score_id);
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_beatmap_pp
                ON scores (
                    beatmap_id,
                    pp DESC
                );
            """)

            # Supports finding the current counting score on a map.
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_counting_beatmap_pp
                ON scores (
                    beatmap_id,
                    pp DESC,
                    submitted_at ASC
                )
                WHERE counting = 1;
            """)

            # Supports:
            # - counting a user's counting scores
            # - retrieving their best scores
            # - retrieving their worst counting score
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_user_counting_pp
                ON scores (
                    user_id,
                    pp DESC,
                    submitted_at ASC
                )
                WHERE counting = 1;
            """)

            # Supports the global leaderboard query.
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_counting_pp
                ON scores (
                    pp DESC,
                    submitted_at ASC
                )
                WHERE counting = 1;
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_all_pp_submission
                ON scores (
                    pp DESC,
                    submitted_at ASC
                );""")


            cur.execute("""
                CREATE TABLE IF NOT EXISTS beatmap_meta (
                        
                    beatmap_id INTEGER PRIMARY KEY,
                    song_title TEXT NOT NULL,
                    difficulty TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    
                    star_rating FLOAT,
                    mode TEXT NOT NULL,
                    length INTEGER NOT NULL,
                    max_combo INTEGER NOT NULL,
                    bpm FLOAT NOT NULL,
                    cs FLOAT NOT NULL,
                    ar FLOAT NOT NULL,
                    ranked_date TEXT,
                    
                    mapper TEXT NOT NULL,
                    tags TEXT,
                    genre TEXT,
                    count_user_plays INTEGER NOT NULL,
                    total_obj INTEGER NOT NULL,
                        
                    background BLOB);
                """)
        
    def __str__(self):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()
            results = cur.execute("""
                SELECT
                    user_id,
                    username,
                    beatmap_id,
                    beatmap,
                    play_max_combo,
                    beatmap_max_combo,
                    mods,
                    score,
                    pp,
                    accuracy,
                    counting,
                    miss_count,
                    submitted_at
                FROM scores
                ORDER BY pp DESC;
            """)

            return_str = ""

            for row in results.fetchall():
                return_str += (
                    f"user_id: {row[0]}, "
                    f"username: {row[1]}, "
                    f"beatmap_id: {row[2]}, "
                    f"beatmap: {row[3]}, "
                    f"combo: {row[4]}/{row[5]}, "
                    f"misscount: {row[11]}, "
                    f"mods: {row[6]}, "
                    f"score: {row[7]}, "
                    f"pp: {row[8]}, "
                    f"accuracy: {row[9]}, "
                    f"submitted at: {row[12]}"
                    f"counting: {row[10]}\n"
                )
            return return_str

    def clear_records(self):
        try:
            with sqlite3.connect(self.db_name) as connection:

                cur = connection.cursor()
                cur.execute("DELETE FROM scores;")
                return True
        except sqlite3.Error as error:
            print(f"Could not clear score database: {error}")
            return False

    def add_beatmap_to_beatmap_metadata(self, beatmap_id: int):
        try:
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()

                already_exists = cur.execute(
                    """
                    SELECT 1
                    FROM beatmap_meta
                    WHERE beatmap_id = ?
                    LIMIT 1;
                    """,
                    (beatmap_id,)
                ).fetchone()

                if already_exists is not None:
                    return True

                try:
                    beatmap = self.client.get_beatmap(beatmap_id)
                except Exception as error:
                    print(f"Could not fetch beatmap {beatmap_id}: {error}")
                    return False

                if beatmap is None:
                    print("Could not find beatmap")
                    return False

                beatmapset = beatmap.beatmapset

                if beatmapset is None:
                    print("Could not find beatmapset metadata")
                    return False


                cur.execute("""
                    INSERT INTO beatmap_meta (
                        beatmap_id,
                        song_title,
                        difficulty,
                        artist,

                        star_rating,
                        mode,
                        length,
                        max_combo,
                        bpm,
                        cs,
                        ar,
                        ranked_date,

                        mapper,
                        tags,
                        genre,
                        count_user_plays,
                        total_obj
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(beatmap_id) DO NOTHING;
                """, (
                    beatmap.id,
                    beatmapset.title,
                    beatmap.version,
                    beatmapset.artist,

                    beatmap.difficulty_rating,
                    str(beatmap.mode),
                    beatmap.hit_length,
                    beatmap.max_combo,
                    beatmap.bpm,
                    beatmap.cs,
                    beatmap.ar,
                    str(beatmapset.ranked_date),

                    beatmap.owners[0].id,
                    beatmapset.tags,
                    str(beatmapset.genre),
                    beatmap.playcount,
                    beatmap.count_circles + beatmap.count_sliders + beatmap.count_spinners
                ))

                return True

        except sqlite3.Error as error:
            print(f"Could not add beatmap metadata: {error}")
            return False
            
    def get_beatmap_display_name(self, beatmap_id:int) -> str:
        try: 
            self.add_beatmap_to_beatmap_metadata(beatmap_id=beatmap_id)
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()

                res = cur.execute("""SELECT artist, song_title, difficulty FROM beatmap_meta WHERE beatmap_id = ?""", (beatmap_id,)).fetchone()
                artist, title, version = res[0], res[1], res[2]
                return f"{artist} - {title} [{version}]"

        except sqlite3.IntegrityError as Error:
            print(f"Could not find beatmap_id or  artist, title, or difficulty for the beatmap in the database: {Error}")
            return False

    def score_exists_in_db(self, score_id:int) -> bool:
        try:
            with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()

                res = cur.execute("""
                        SELECT EXISTS(
                            SELECT 1
                            FROM scores
                            WHERE score_id = ?
                        );
                    """, (score_id,))

                ## NOTE: EXISTS is a subquery which returns 1 or 0, from which SELECT grabs
                if res.fetchone()[0] == 1:
                    return True
                else:
                    return False
                
        except sqlite3.IntegrityError as Error:
            print(f"Error while checking for score: {Error}")
            return    

    def get_beatmap_max_combo(self, beatmap_id: int) -> int | None:
        try:
            with sqlite3.connect(self.db_name) as connection:
                row = connection.execute(
                    """
                    SELECT max_combo
                    FROM beatmap_meta
                    WHERE beatmap_id = ?;
                    """,
                    (beatmap_id,)
                ).fetchone()

            return None if row is None else row[0]
        except sqlite3.IntegrityError as Error:
            print(f"could not get beatmap max: {Error}")
            return False

    def add_score(self, score_object: osu.objects.SoloScore):
        if score_object.beatmap_id is None:
            print("Could not add score: score has no beatmap_id.")
            return "invalid"
        elif score_object.pp is None:
            print("Could not add score: score has no pp value.")
            return "invalid"
        else:
            if self.score_exists_in_db(score_object.id):
                print("Score already submitted")
                return "already submitted"
                
            if not self.add_beatmap_to_beatmap_metadata(score_object.beatmap_id):
                print("Failed to add beatmap metadata")
                return "internal"

        username = score_object.user.username
        beatmap_name = self.get_beatmap_display_name(score_object.beatmap_id)
        beatmap_max_combo = self.get_beatmap_max_combo(score_object.beatmap_id)

        miss_count = score_object.statistics.miss if score_object.statistics.miss is not None else 0
        submitted_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")

        mods = [mod.mod.value for mod in score_object.mods if mod.mod.value != "CL"]
        # if empty list, need to convert to no mod int value AKA 0
        try:
            mods_int = int(osu.enums.Mods.parse_any_list(mods)) if mods else 0
            
        except (KeyError, ValueError, TypeError, IndexError):
            print(f"Unsupported mods: {mods}")
            return False

        try:
            with sqlite3.connect(self.db_name) as connection:
                connection.execute("PRAGMA foreign_keys = ON;")
                cur = connection.cursor()

                team_row = cur.execute("""
                        SELECT team FROM users WHERE osu_id = ?
                    """, (score_object.user_id,)).fetchone()

                if team_row is None:
                    print("User is not registered")
                    return "invalid"

                team = team_row[0]
                
                res = cur.execute("""
                    INSERT INTO scores (
                        user_id,
                        username,
                        beatmap_id,
                        beatmap,
                        play_max_combo,
                        beatmap_max_combo,
                        mods,
                        score,
                        pp,
                        accuracy,
                        score_id,
                        team,
                        miss_count,
                        submitted_at,
                        counting
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, beatmap_id)
                    DO UPDATE SET
                        username = excluded.username,
                        beatmap = excluded.beatmap,
                        play_max_combo = excluded.play_max_combo,
                        beatmap_max_combo = excluded.beatmap_max_combo,
                        mods = excluded.mods,
                        score = excluded.score,
                        pp = excluded.pp,
                        accuracy = excluded.accuracy,
                        score_id = excluded.score_id,
                        team = excluded.team,
                        miss_count = excluded.miss_count,
                        submitted_at = excluded.submitted_at,
                        counting = excluded.counting
                    WHERE scores.pp < excluded.pp
                    RETURNING score_id;     
                    """, (
                    score_object.user_id,
                    score_object.user.username,
                    score_object.beatmap_id,
                    beatmap_name,
                    score_object.max_combo,
                    beatmap_max_combo,
                    mods_int,
                    score_object.total_score,
                    score_object.pp,
                    score_object.accuracy,
                    score_object.id,
                    team,
                    miss_count,
                    submitted_at,
                    0 #counting is automatically set to false, if autofill, will be reset to 1

                )).fetchone()

                if res is None:
                    print("added score was not better")
                    return "already submitted"
                else:
                    previous_map_score = cur.execute(
                        """
                        SELECT username, user_id, pp, score_id
                        FROM scores
                        WHERE beatmap_id = ?
                        AND counting = 1
                        ORDER BY
                            pp DESC,
                            submitted_at ASC
                        LIMIT 1;
                        """,
                        (score_object.beatmap_id,)
                    ).fetchone()

                    score_counted = self.update_counting_on_beatmap(cur, score_object.beatmap_id, score_object.id, score_object.user_id)
                    
                    return "success"

        except sqlite3.IntegrityError as error:
            print(f"Could not add score: {error}")
            return "internal_failed"
            
    def get_recent_score(self, user_id:int, pos=0):
        return self.client.get_user_scores(user_id, osu.UserScoreType.RECENT, include_fails=True, limit=1 + pos, mode="osu")
    
    def get_top_score_on_beatmap(self, beatmap_id:int) -> tuple[str, float, int]:
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()

            # NOTE LIMIT 1 IS FOR THE AUTOFILL CONDIITON WHERE EVERYTHING IS COUNTED, FOR NON-AUTO ONLY ONE VALUE SHOULD BE COUNTING
            res = cur.execute("""SELECT username, pp, score_id 
                        FROM scores
                        WHERE beatmap_id = ? AND counting = 1 
                        ORDER BY pp DESC 
                        LIMIT 1""", (beatmap_id,)).fetchone()
            
            if res is None:
                # print(f"No counting score on the beatmap {beatmap_id} currently exists")
                return False
            
            # print(f"The current best score on {beatmap_id} is {res[0]}'s score worth {res[1]}pp!")
            return(res)
    
    def calculate_leaderboard_pp(
        self,
        weighting: float,
        max_num_scores: int
    ) -> dict[str, float]:

        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()

            teams = [
                row[0]
                for row in cur.execute(
                    "SELECT DISTINCT team FROM scores;"
                ).fetchall()
            ]

            if self.autofill:
                rows = cur.execute(
                    """
                    SELECT
                        user_id,
                        beatmap_id,
                        team,
                        pp,
                        submitted_at,
                        score_id
                    FROM scores
                    ORDER BY
                        pp DESC,
                        submitted_at ASC;
                    """
                ).fetchall()
            else:
                rows = cur.execute(
                    """
                    SELECT
                        user_id,
                        beatmap_id,
                        team,
                        pp,
                        submitted_at,
                        score_id
                    FROM scores
                    WHERE counting = 1
                    ORDER BY
                        pp DESC,
                        submitted_at ASC;
                    """
                ).fetchall()

            claimed_maps = set()
            player_score_counts = defaultdict(int)
            owned_scores = []

            # Phase 1: determine which score owns each map.
            for (
                user_id,
                beatmap_id,
                team,
                pp,
                submitted_at,
                score_id
            ) in rows:

                if beatmap_id in claimed_maps:
                    continue

                if self.autofill:
                    # Non-autofill has already enforced this when assigning
                    # counting values.
                    if (
                        player_score_counts[user_id]
                        >= self.max_counting_scores
                    ):
                        continue

                    player_score_counts[user_id] += 1

                claimed_maps.add(beatmap_id)

                owned_scores.append(
                    (
                        team,
                        pp,
                        beatmap_id,
                        score_id
                    )
                )

            # Phase 2: calculate each team's total from the maps it owns.
            team_scores = {team: 0.0 for team in teams}
            team_score_counts = {team: 0 for team in teams}
            team_weightings = {team: 1.0 for team in teams}

            # owned_scores remains globally ordered by PP because rows was
            # globally ordered.
            for team, pp, beatmap_id, score_id in owned_scores:
                # The team still owns and blocks this map even when the
                # score does not fit into its scoring limit.
                if team_score_counts[team] >= max_num_scores:
                    continue

                team_scores[team] += pp * team_weightings[team]
                team_score_counts[team] += 1
                team_weightings[team] *= weighting

            for team, total_pp in team_scores.items():
                print(f"team {team}: {total_pp}pp")

            return team_scores

    def update_counting_on_beatmap(self, cur: sqlite3.Cursor, beatmap_id: int, score_id: int, user_id: int) -> bool:
        if self.autofill:
            cur.execute(
                """
                UPDATE scores
                SET counting = 1
                WHERE score_id = ?;
                """,
                (score_id,)
            )
            return True

        # Get the submitted score's PP.
        added_score_row = cur.execute(
            """
            SELECT pp
            FROM scores
            WHERE score_id = ?;
            """,
            (score_id,)
        ).fetchone()

        if added_score_row is None:
            print(f"Could not find submitted score {score_id}")
            return False

        added_score_pp = added_score_row[0]

        map_counting_score = cur.execute(
            """
            SELECT score_id, user_id, pp
            FROM scores
            WHERE beatmap_id = ?
            AND counting = 1
            LIMIT 1;
            """,
            (beatmap_id,)
        ).fetchone()

        if map_counting_score is not None:
            map_counting_id, map_counting_user_id, map_counting_pp = (map_counting_score)

            if added_score_pp <= map_counting_pp:
                return False
            
        else:
            map_counting_id = None

        # Count the player's currently counting scores.
        player_counting_count = cur.execute(
            """
            SELECT COUNT(*)
            FROM scores
            WHERE user_id = ?
            AND counting = 1;
            """,
            (user_id,)
        ).fetchone()[0]

        worst_counting_id = None

        if player_counting_count >= self.max_counting_scores:
            worst_counting_score = cur.execute(
                """
                SELECT score_id, pp
                FROM scores
                WHERE user_id = ?
                AND counting = 1
                ORDER BY
                    pp ASC,
                    submitted_at DESC
                LIMIT 1;
                """,
                (user_id,)
            ).fetchone()

            if worst_counting_score is None:
                print("Could not find player's lowest counting score.")
                return False

            worst_counting_id, worst_counting_pp = worst_counting_score

            # Existing score wins a PP tie because it was submitted first.
            if added_score_pp <= worst_counting_pp:
                print(
                    "Player's existing counting scores are at least as good; "
                    "new score will not count."
                )
                return False

        # At this point, the score passes both requirements:
        # 1. It beats the current counting score on the map, if one exists.
        # 2. It is good enough to enter the player's counting scores.

        # Disable the previous map winner before enabling the new one.
        if map_counting_id is not None:
            cur.execute(
                """
                UPDATE scores
                SET counting = 0
                WHERE score_id = ?;
                """,
                (map_counting_id,)
            )

        cur.execute(
            """
            UPDATE scores
            SET counting = 1
            WHERE score_id = ?;
            """,
            (score_id,)
        )

        # If the player was already at their limit, remove their previous
        # lowest counting score. That score's map remains empty.
        if worst_counting_id is not None:
            cur.execute(
                """
                UPDATE scores
                SET counting = 0
                WHERE score_id = ?;
                """,
                (worst_counting_id,)
            )

        return True

class BountyTracker(OsuScoreDB):
    def __init__(self, db_name, osu_client: osu.Client, filter: ScoreFilter):
        self.osu_client = osu_client
        self.db_name = db_name
        self.filter = filter

        OsuScoreDB.__init__(self, self.db_name, self.osu_client, True, max_counting_scores=1000)

    def submit_score(self, score_object: osu.objects.SoloScore) -> str:
        status = self.filter.check_score(
            score_object,
            score_object.ended_at
        )

        if status != "valid":
            return status

        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()

            res = cur.execute("""
                SELECT points FROM filters WHERE beatmap_id = ?
            """, (score_object.beatmap_id,)).fetchone()

            if res is None:
                return "points_failed"

            score_object.pp = res[0]

        res = super().add_score(score_object)

        if res == "success":
            print("Player has collected a bounty")
            return "success"

        elif res == "already submitted":
            print("Player has already collected this bounty")
            return "already"

        else:
            print("Internal issue encountered")
            return "adding_internal_failed"

    def get_total_bounties(self):
        with sqlite3.connect(self.db_name) as connection:
                cur = connection.cursor()
                return cur.execute("""SELECT COUNT(*) FROM filters""").fetchone()[0]

    def get_total_points(self):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()
            return cur.execute("""SELECT SUM(points) FROM filters""").fetchone()[0]


    def get_user_total_points(self,osu_id):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()
            return cur.execute("""SELECT CAST(SUM(scores.pp) AS INT) FROM scores WHERE user_id = ?""",(osu_id,)).fetchone()[0]

    def get_user_total_passes(self,osu_id):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()
            return cur.execute("""SELECT COUNT(*) FROM scores WHERE user_id = ?""",(osu_id,)).fetchone()[0]

    def calculate_player_leaderboard(self):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()

            # left join to include users who have no scores on the display
            return cur.execute("""
                SELECT
                    users.osu_username,
                    CAST(COUNT(scores.score_id) AS TEXT),
                    COALESCE(CAST(SUM(scores.pp) AS INTEGER), 0) AS points,
                    users.discord_id
                FROM users
                LEFT JOIN scores
                    ON users.osu_id = scores.user_id
                GROUP BY users.osu_id
                ORDER BY points DESC, users.osu_username ASC;
            """).fetchall()

    def show_user_stats(self, user_id):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()

            rows = cur.execute("""
                SELECT
                    filters.beatmap_id,
                    filters.beatmap,
                    scores.score_id IS NOT NULL AS passed,
                    scores.score,
                    scores.accuracy,
                    (scores.play_max_combo || '/' || scores.beatmap_max_combo) AS combo,
                    scores.miss_count,
                    scores.submitted_at,
                    scores.mods,
                    scores.pp

                FROM filters
                LEFT JOIN scores
                    ON filters.beatmap_id = scores.beatmap_id
                    AND scores.user_id = ?
                ORDER BY filters.points ASC, filters.pool_order ASC;
            """, (user_id,)).fetchall()

            return {
                beatmap_id: {
                    "beatmap": beatmap,
                    "passed": bool(passed),
                    "points" : pp
                }
                for (
                    beatmap_id,
                    beatmap,
                    passed,
                    score,
                    accuracy,
                    combo,
                    miss_count,
                    submitted_at,
                    mods,
                    pp
                ) in rows
            }

    def show_beatmap_stats(self, beatmap_id: int):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()

            res = cur.execute("""
                SELECT 1 FROM filters
                WHERE beatmap_id = ?;
            """, (beatmap_id,)).fetchone()

            if res is None:
                print("There were no bounties with this beatmap_id")
                return None

            return cur.execute("""
                SELECT 
                beatmap,
                beatmap_id,
                username, 
                accuracy,
                miss_count,
                submitted_at,
                mods,
                users.discord_id
                FROM scores
                LEFT JOIN users
                    ON users.osu_id = scores.user_id
                WHERE beatmap_id = ?
                ORDER BY submitted_at ASC;
            """, (beatmap_id,)).fetchall()

    def get_beatmap_num_passes(self, beatmap_id:int):
        with sqlite3.connect(self.db_name) as connection:
            cur = connection.cursor()
            return cur.execute("""SELECT COUNT(*) FROM scores WHERE beatmap_id = ?""",(beatmap_id,)).fetchone()[0]


## FOR GETTING THE MAPS INTO THE BOT

def add_one_point_bounties(sfdb, bt, competition_start, competition_end):
    NM = 0
    EZ = 1 << 1
    HD = 1 << 3
    HR = 1 << 4
    DT = 1 << 6

    starts_at = competition_start.isoformat(timespec="microseconds")
    closes_at = competition_end.isoformat(timespec="microseconds")

    # (beatmap_id, mods, hd_pref)
    bounties = [
        # NM
        (5619911, NM, False),
        (4880525, NM, False),
        (5152688, NM, False),
        (5484552, NM, False),
        (4509874, NM, False),
        (5831077, NM, False),

        # HD
        (5000768, HD, False),
        (5416117, HD, False),
        (4864408, HD, False),
        (4076864, HD, False),

        # HR
        (2123199, HR, True),
        (6017838, HR, True),
        (5434369, HR, True),
        (3569579, HR, True),

        # DT
        (3902780, DT, True),
        (2741605, DT, True),
        (5396892, DT, True),
        (3699898, DT, True),
        (6017972, DT, True),
        (4501688, DT, True),

        # EZ
        (2721306, EZ, True),

        # EZDT
        (5409383, EZ | DT, True),
    ]

    for pool_order, (beatmap_id, mods, hd_pref) in enumerate(
        bounties, start=1
    ):
        if not bt.add_beatmap_to_beatmap_metadata(beatmap_id):
            print(f"Could not retrieve metadata for {beatmap_id}")
            continue

        sfdb.create_bounty(
            beatmap_id=beatmap_id,
            beatmap=bt.get_beatmap_display_name(beatmap_id),
            hd_pref=hd_pref,
            mods=mods,
            start_time=starts_at,
            end_time=closes_at,
            points=1,
            pool_order=pool_order
        )

def add_two_point_bounties(sfdb, bt, competition_start, competition_end):
    NM = 0
    EZ = 1 << 1
    HD = 1 << 3
    HR = 1 << 4
    DT = 1 << 6

    starts_at = competition_start.isoformat(timespec="microseconds")
    closes_at = competition_end.isoformat(timespec="microseconds")

    # (beatmap_id, mods, hd_pref)
    bounties = [
        # NM
        (3826033, NM, False),
        (5658166, NM, False),
        (5320314, NM, False),
        (4676798, NM, False),
        (4791224, NM, False),
        (2689617, NM, False),

        # HD
        (4317678, HD, False),
        (5149781, HD, False),
        (1023507, HD, False),
        (3300021, HD, False),

        # HR
        (1514256, HR, True),
        (5426154, HR, True),
        (5856023, HR, True),
        (441740, HR, True),

        # DT
        (5848202, DT, True),
        (3880952, DT, True),
        (4155780, DT, True),
        (4924155, DT, True),
        (246397, DT, True),
        (4151066, DT, True),

        # EZ
        (4417369, EZ, True),

        # EZDT
        (4995025, EZ | DT, True),
    ]

    for pool_order, (beatmap_id, mods, hd_pref) in enumerate(
        bounties, start=1
    ):
        if not bt.add_beatmap_to_beatmap_metadata(beatmap_id):
            print(f"Could not retrieve metadata for {beatmap_id}")
            continue

        sfdb.create_bounty(
            beatmap_id=beatmap_id,
            beatmap=bt.get_beatmap_display_name(beatmap_id),
            hd_pref=hd_pref,
            mods=mods,
            start_time=starts_at,
            end_time=closes_at,
            points=2,
            pool_order=pool_order
        )

def add_three_point_bounties(sfdb, bt, competition_start, competition_end):
    NM = 0
    EZ = 1 << 1
    HD = 1 << 3
    HR = 1 << 4
    DT = 1 << 6

    starts_at = competition_start.isoformat(timespec="microseconds")
    closes_at = competition_end.isoformat(timespec="microseconds")

    # (beatmap_id, mods, hd_pref)
    bounties = [
        # NM
        (5813234, NM, False),
        (5108089, NM, False),
        (4662226, NM, False),
        (2244108, NM, False),
        (4634524, NM, False),
        (5002945, NM, False),

        # HD
        (3640197, HD, False),
        (2795499, HD, False),
        (3768762, HD, False),
        (5658494, HD, False),

        # HR
        (5642488, HR, True),
        (5595372, HR, True),
        (4613647, HR, True),
        (4402935, HR, True),

        # DT
        (2049247, DT, True),
        (144026, DT, True),
        (107434, DT, True),
        (2348896, DT, True),
        (4989677, DT, True),
        (4763983, DT, True),

        # EZ
        (4839341, EZ, True),

        # EZDT
        (5245966, EZ | DT, True),
    ]

    for pool_order, (beatmap_id, mods, hd_pref) in enumerate(
        bounties, start=1
    ):
        if not bt.add_beatmap_to_beatmap_metadata(beatmap_id):
            print(f"Could not retrieve metadata for {beatmap_id}")
            continue

        sfdb.create_bounty(
            beatmap_id=beatmap_id,
            beatmap=bt.get_beatmap_display_name(beatmap_id),
            hd_pref=hd_pref,
            mods=mods,
            start_time=starts_at,
            end_time=closes_at,
            points=3,
            pool_order=pool_order
        )


if __name__ == "__main__":
    dotenv_path = find_dotenv()
    load_dotenv(dotenv_path)

    client_id = int(os.environ["client_id"])
    client_secret = os.environ["client_secret"]
    redirect_url = "http://127.0.0.1:8080"

    osu_client = osu.Client.from_credentials(
        client_id,
        client_secret,
        redirect_url
    )
    udb = UserDB("bounty.db", osu_client)
    sfdb = ScoreFilter("bounty.db")
    bt = BountyTracker("bounty.db", osu_client, sfdb)

    print(bt.show_beatmap_stats(5619911))

    add_one_point_bounties(sfdb, bt, competition_start, competition_end)
    add_two_point_bounties(sfdb, bt, competition_start, competition_end)
    add_three_point_bounties(sfdb, bt, competition_start, competition_end)

    


    

    # print(bt.show_user_stats(osu_id))
    # bt.show_beatmap_stats(beatmap_id=651744)


    # db.pretty_print()

    # players = [
    # # Red team
    # (1, 7562902, "red"),           # mrekk

    # # Blue team
    # (2, 14715160, "blue"),         # cryshina
    # (3, 15406985, "blue"),         # Ivaxa
    # (4, 9269034, "blue"),          # Akolibed
    # (5, 10549880, "blue"),         # NINERIK
    # (6, 13108233, "blue"),         # milosz
    # (7, 11367222, "blue"),         # lifeline
    # (8, 12779141, "blue"),         # gnahus
    # (9, 4175698, "blue"),          # sytho
    # (10, 13211727, "blue"),        # NyanPotato
    # (11, 5033077, "blue"),         # Zylice
    # (12, 12137295, "blue"),        # jahkon
    # (13, 21207816, "blue"),        # bored yes
    # (14, 8251785, "blue"),         # killer2007
    # (15, 6404583, "blue"),         # PLOXARU
    # (16, 25444680, "blue"),        # androgenic / originset
    # (17, 19851850, "blue"),        # cloppit
    # (18, 11496364, "blue"),        # JappaDeKappa
    # (19, 6725771, "blue"),         # Cloudpaw
    # (20, 12834269, "blue"),        # roaz
    # ]

    # db.clear_records()
    # udb.clear_records()

    # print("Adding users")

    # for discord_id, osu_id, team in players:
    #     added = udb.add_user(
    #         discord_id=discord_id,
    #         osu_id=osu_id,
    #         team=team
    #     )

    #     if added:
    #         print(f"Added osu! user {osu_id} to team {team}")
    #     else:
    #         print(f"Could not add osu! user {osu_id}")

    # print("\nGoing through player scores")

    # total_scores_added = 0

    # for player_number, (_, osu_id, team) in enumerate(
    #     players,
    #     start=1
    # ):
    #     print(
    #         f"\nFetching player {player_number}/{len(players)}: "
    #         f"{osu_id} ({team})"
    #     )

    #     try:
    #         top_scores = osu_client.get_user_scores(
    #             osu_id,
    #             osu.UserScoreType.BEST,
    #             limit=100,
    #             mode='osu'
    #         )
    #     except Exception as error:
    #         print(f"Could not retrieve scores for {osu_id}: {error}")
    #         continue

    #     score_count = len(top_scores)

    #     for score_number, score in enumerate(top_scores, start=1):
    #         print(
    #             f"Adding score {score_number}/{score_count} "
    #             f"for user {osu_id}: "
    #             f"{score.pp}pp on beatmap {score.beatmap_id}"
    #         )

            # if db.add_score(score):
    #             total_scores_added += 1

    # print(f"\nSuccessfully added {total_scores_added} scores")

    # print("\n--- LEADERBOARD RESULTS ---")
    # db.calculate_leaderboard_pp(
    #     weighting=0.95,
    #     max_num_scores=10,
    # )
