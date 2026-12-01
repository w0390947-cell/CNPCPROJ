"""Independent case identities; pre-existing digest files remain readable in place."""

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import TypeVar

from oilfield_energy.workflows.research_case.api import freeze
from oilfield_energy.workflows.research_case.contracts import ResearchCase, ResearchCaseConflict
from oilfield_energy.workflows.research_case.contracts_inventory import (
    NetworkCaseEntry,
    NetworkResearchCase,
)

Case = TypeVar("Case", ResearchCase, NetworkResearchCase)


def freeze_network(case: NetworkResearchCase) -> tuple[str, bytes]:
    raw = json.dumps(
        case.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return sha256(raw).hexdigest(), raw


def available_name(title: str, occupied: set[str], *, copy: bool = False) -> str:
    title = title.strip()
    if not title:
        raise ValueError("请输入算例名称")
    if not copy and title not in occupied:
        return title
    base = re.sub(r"（副本(?: [0-9]+)?）$", "", title)
    index = 1
    while True:
        suffix = "（副本）" if index == 1 else f"（副本 {index}）"
        candidate = base[: 100 - len(suffix)] + suffix
        if candidate not in occupied:
            return candidate
        index += 1


class ResearchCatalog:
    def __init__(self, directory: Path):
        self.path = directory / "cases.sqlite3"

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS cases (
                case_id TEXT PRIMARY KEY, input_sha256 TEXT UNIQUE NOT NULL,
                title TEXT UNIQUE NOT NULL, request_sha256 TEXT NOT NULL, payload BLOB NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS member_inputs (
                input_sha256 TEXT PRIMARY KEY, title TEXT NOT NULL, payload BLOB NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS network_case_index (
                case_id TEXT PRIMARY KEY REFERENCES cases(case_id), regions TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS network_case_archive (
                case_id TEXT NOT NULL REFERENCES cases(case_id),
                input_sha256 TEXT NOT NULL, payload BLOB NOT NULL,
                PRIMARY KEY (case_id, input_sha256)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS legacy_case_archive (
                input_sha256 TEXT PRIMARY KEY, payload BLOB NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS network_case_edits (
                case_id TEXT PRIMARY KEY REFERENCES cases(case_id)
            )""")
            yield db

    def entries(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        with self.connection() as db:
            return dict(
                db.execute(
                    "SELECT input_sha256, input_sha256 FROM member_inputs UNION ALL "
                    "SELECT input_sha256, case_id FROM cases WHERE case_id NOT IN "
                    "(SELECT case_id FROM network_case_index)"
                )
            )

    def digest(self, case_id: str) -> str:
        if re.fullmatch(r"[a-f0-9]{64}", case_id):
            return case_id  # Links to historical files use their original key.
        if self.path.exists():
            with self.connection() as db:
                row = db.execute(
                    "SELECT input_sha256 FROM cases WHERE case_id=?", (case_id,)
                ).fetchone()
                if row:
                    return row[0]
        raise KeyError(case_id)

    def read(self, digest: str) -> bytes:
        if self.path.exists():
            with self.connection() as db:
                row = db.execute(
                    "SELECT payload FROM cases WHERE input_sha256=? AND case_id NOT IN "
                    "(SELECT case_id FROM network_case_index) UNION ALL "
                    "SELECT payload FROM member_inputs WHERE input_sha256=? UNION ALL "
                    "SELECT payload FROM legacy_case_archive WHERE input_sha256=?",
                    (digest, digest, digest),
                ).fetchone()
                if row:
                    return row[0]
        raise FileNotFoundError(digest)

    def network_entries(self) -> list[NetworkCaseEntry]:
        if not self.path.exists():
            return []
        with self.connection() as db:
            return [
                NetworkCaseEntry(
                    case_id=i, input_sha256=d, title=t, regions=json.loads(r)
                )
                for i, d, t, r in db.execute(
                    "SELECT case_id,input_sha256,title,regions FROM cases "
                    "JOIN network_case_index USING(case_id)"
                )
            ]

    def network_case(self, case_id: str) -> NetworkResearchCase | None:
        if not self.path.exists():
            return None
        with self.connection() as db:
            row = db.execute(
                "SELECT payload,input_sha256 FROM cases JOIN network_case_index "
                "USING(case_id) WHERE case_id=? OR input_sha256=? ORDER BY case_id=? DESC",
                (case_id, case_id, case_id),
            ).fetchone()
            if row is None:
                row = db.execute(
                    "SELECT payload,input_sha256 FROM network_case_archive WHERE input_sha256=?",
                    (case_id,),
                ).fetchone()
        return self._checked_network(row)

    @staticmethod
    def _checked_network(row: tuple[bytes, str] | None) -> NetworkResearchCase | None:
        if row is None:
            return None
        if sha256(row[0]).hexdigest() != row[1]:
            raise ValueError("算例内容与输入摘要不一致")
        return NetworkResearchCase.model_validate_json(row[0])

    def has_network_revision(self, case_id: str, digest: str) -> bool:
        return self.network_revision(case_id, digest) is not None

    def network_revision(self, case_id: str, digest: str) -> NetworkResearchCase | None:
        with self.connection() as db:
            return self._network_revision(db, case_id, digest)

    @classmethod
    def _network_revision(
        cls, db: sqlite3.Connection, case_id: str, digest: str,
    ) -> NetworkResearchCase | None:
        row = db.execute(
            "SELECT payload,input_sha256 FROM cases JOIN network_case_index USING(case_id) "
            "WHERE (case_id=? OR input_sha256=?) AND input_sha256=? UNION ALL "
            "SELECT payload,input_sha256 FROM network_case_archive "
            "WHERE (case_id=? OR input_sha256=?) AND input_sha256=?",
            (case_id, case_id, digest, case_id, case_id, digest),
        ).fetchone()
        return cls._checked_network(row)

    def has_user_edit(self, case_id: str) -> bool:
        with self.connection() as db:
            return db.execute(
                "SELECT 1 FROM network_case_edits WHERE case_id=?", (case_id,),
            ).fetchone() is not None

    def update_network(
        self, case_id: str, expected: str, original: NetworkResearchCase,
        case: NetworkResearchCase, historical_names: Callable[[], set[str]],
    ) -> tuple[str, NetworkResearchCase]:
        title = case.title.strip()
        if not title:
            raise ValueError("请输入算例名称")
        case = case.model_copy(update={"title": title})
        digest, payload = freeze_network(case)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT payload,input_sha256,title,regions FROM cases "
                "LEFT JOIN network_case_index USING(case_id) WHERE case_id=?",
                (case_id,),
            ).fetchone()
            if row is not None and row[3] is not None:
                if sha256(row[0]).hexdigest() != row[1]:
                    raise ValueError("算例内容与输入摘要不一致")
                old_digest, old_payload = row[1], row[0]
            else:
                if row is None and original.source_recipe_sha256 != case_id:
                    raise KeyError(case_id)
                old_digest, old_payload = freeze_network(original)
            self._verify_network_case(db, case)
            if digest == old_digest:
                return digest, case
            if old_digest != expected:
                raise ResearchCaseConflict("原算例已被更新。当前草稿已保留，可另存为新算例，或重新打开最新版本。")
            occupied = db.execute(
                "SELECT 1 FROM cases WHERE title=? AND case_id<>?", (title, case_id),
            ).fetchone()
            renaming = title != (row[2] if row is not None else original.title)
            if occupied or (renaming and (
                title in historical_names()
                or db.execute("SELECT 1 FROM member_inputs WHERE title=?", (title,)).fetchone()
            )):
                raise ValueError("该算例名称已被使用")
            regions = json.dumps(case.network.members)
            if row is None:
                db.execute("INSERT INTO cases VALUES (?, ?, ?, ?, ?)",
                           (case_id, digest, title, old_digest, payload))
                db.execute("INSERT INTO network_case_index VALUES (?, ?)", (case_id, regions))
            else:
                if row[3] is None:
                    if sha256(row[0]).hexdigest() != row[1] or row[1] != original.source_recipe_sha256:
                        raise ResearchCaseConflict("原算例已被更新，请重新打开")
                    db.execute("INSERT OR IGNORE INTO legacy_case_archive VALUES (?, ?)", (row[1], row[0]))
                    db.execute("INSERT INTO network_case_index VALUES (?, ?)", (case_id, regions))
                else:
                    db.execute("UPDATE network_case_index SET regions=? WHERE case_id=?", (regions, case_id))
                db.execute("UPDATE cases SET input_sha256=?, title=?, payload=? WHERE case_id=?",
                           (digest, title, payload, case_id))
            db.execute("INSERT OR IGNORE INTO network_case_archive VALUES (?, ?, ?)", (case_id, old_digest, old_payload))
            db.execute("INSERT OR IGNORE INTO network_case_edits VALUES (?)", (case_id,))
        return digest, case

    def attach_network_profiles(
        self, updates: tuple[tuple[str, str, NetworkResearchCase], ...]
    ) -> None:
        """Publish compatible successors atomically, keeping every original payload."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for case_id, expected, case in updates:
                row = db.execute(
                    "SELECT payload,input_sha256,title,regions FROM cases JOIN network_case_index "
                    "USING(case_id) WHERE case_id=?",
                    (case_id,),
                ).fetchone()
                digest, payload = freeze_network(case)
                self._verify_network_case(db, case)
                if row is not None and row[1] == digest and sha256(row[0]).hexdigest() == digest:
                    continue
                if row is None or row[1] != expected or sha256(row[0]).hexdigest() != expected:
                    raise ValueError("算例目录在准备期间已更新，请重新读取迁移输入")
                if case.title != row[2] or case.network.members != json.loads(row[3]):
                    raise ValueError("仿真输入升级须保留已保存算例名称和成员")
                if digest != expected:
                    db.execute("INSERT OR IGNORE INTO network_case_archive VALUES (?, ?, ?)", (case_id, expected, row[0]))
                    db.execute("UPDATE cases SET payload=?, input_sha256=? WHERE case_id=?", (payload, digest, case_id))

    @classmethod
    def _verify_network_case(
        cls, db: sqlite3.Connection, case: NetworkResearchCase
    ) -> None:
        case.require_simulation_input()
        for region, pin in zip(case.network.regions, case.member_cases):
            single = cls._network_revision(db, pin.case_id, pin.input_sha256)
            if single is None:
                raise ValueError("集群引用的单微网版本不存在或摘要不一致")
            if single.fleet_profile is None:
                raise ValueError("集群成员缺少已保存的仿真输入")
            if (
                single.network.regions != [region]
                or single.network.sources != case.network.sources
            ):
                raise ValueError("集群区域资料与引用的单微网版本不一致")

    def create(
        self,
        case_id: str,
        case: ResearchCase,
        historical_names: Callable[[], set[str]],
        members: list[tuple[str, str, bytes]],
    ) -> tuple[str, ResearchCase]:
        return self._create(case_id, case, historical_names, members, freeze)

    def create_network(
        self,
        case_id: str,
        case: NetworkResearchCase,
        historical_names: Callable[[], set[str]],
    ) -> NetworkCaseEntry:
        digest, saved = self._create(
            case_id, case, historical_names, [], freeze_network
        )
        return NetworkCaseEntry(
            case_id=case_id,
            title=saved.title,
            input_sha256=digest,
            regions=saved.network.members,
        )

    def _create(
        self,
        case_id: str,
        case: Case,
        historical_names: Callable[[], set[str]],
        members: list[tuple[str, str, bytes]],
        encode: Callable[[Case], tuple[str, bytes]],
    ) -> tuple[str, Case]:
        submitted, _ = encode(case)
        case_type = type(case)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if isinstance(case, NetworkResearchCase):
                self._verify_network_case(db, case)
            row = db.execute(
                "SELECT request_sha256, input_sha256, payload FROM cases WHERE case_id=?",
                (case_id,),
            ).fetchone()
            if row:
                if row[0] != submitted:
                    raise ValueError("该算例编号已保存其他输入，请重新新建")
                if sha256(row[2]).hexdigest() != row[1]:
                    raise ValueError("算例内容与输入摘要不一致")
                return row[1], case_type.model_validate_json(row[2])
            db.executemany(
                "INSERT OR IGNORE INTO member_inputs VALUES (?, ?, ?)", members
            )
            occupied = historical_names() | {
                r[0]
                for r in db.execute(
                    "SELECT title FROM cases UNION SELECT title FROM member_inputs"
                )
            }
            title = available_name(case.title, occupied)
            saved = case.model_copy(update={"title": title})
            digest, raw = encode(saved)
            db.execute(
                "INSERT INTO cases VALUES (?, ?, ?, ?, ?)",
                (case_id, digest, title, submitted, raw),
            )
            if isinstance(saved, NetworkResearchCase):
                db.execute(
                    "INSERT INTO network_case_index VALUES (?, ?)",
                    (case_id, json.dumps(saved.network.members)),
                )
            return digest, saved
