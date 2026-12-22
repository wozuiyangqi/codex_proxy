"""A small MySQL schema grammar. Only reconstructed statements reach the server.

The subset has no qualified identifiers, expressions, executable comments, user
variables, procedures, clients' commands, row contents or multiple statements.
"""

import re
from dataclasses import dataclass

TOKEN = re.compile(
    r"""\s*(?:([A-Za-z_][A-Za-z_0-9]*|[0-9]+(?:\.[0-9]+)?|[(),;*=])|(\x60[A-Za-z_][A-Za-z_0-9]{0,63}\x60)|('[^'\\;\x00-\x1f]{0,240}'))"""
)
NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,63}")
SIMPLE = {
    "INT",
    "INTEGER",
    "BIGINT",
    "SMALLINT",
    "TINYINT",
    "MEDIUMINT",
    "DATE",
    "DATETIME",
    "TIMESTAMP",
    "TIME",
    "JSON",
    "TEXT",
    "LONGTEXT",
    "MEDIUMTEXT",
    "BOOLEAN",
    "BOOL",
    "DOUBLE",
    "FLOAT",
}
INTEGER = {"INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "MEDIUMINT"}
SUPPORTED = (
    "仅支持单条 MySQL 结构查询、COUNT(*)、InnoDB 建表、新增可空列或普通索引。"
    "不能跨库、执行脚本、读取业务行、删除或覆盖数据。"
)
QUOTE = chr(96)


@dataclass(frozen=True)
class Statement:
    kind: str
    table: str
    sql: str
    impact: str
    object_name: str = ""

    @property
    def write(self):
        return self.kind in ("create", "column", "index")


def quoted(word):
    if not NAME.fullmatch(word):
        raise ValueError("只允许英文字母、数字和下划线组成的标识符")
    return QUOTE + word + QUOTE


class Parser:
    def __init__(self, text):
        if not text or len(text) > 12000:
            raise ValueError("SQL 长度须为 1 至 12000 个字符")
        text = text.strip()
        self.tokens = []
        offset = 0
        while offset < len(text):
            token = TOKEN.match(text, offset)
            if not token or len(self.tokens) >= 1800:
                raise ValueError(SUPPORTED)
            self.tokens.append(next(k for k in token.groups() if k is not None))
            offset = token.end()
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else ""

    def take(self):
        word = self.peek()
        if not word:
            raise ValueError(SUPPORTED)
        self.pos += 1
        return word

    def accept(self, keyword):
        if self.peek().upper() != keyword:
            return False
        self.pos += 1
        return True

    def require(self, keyword):
        if not self.accept(keyword):
            raise ValueError(SUPPORTED)

    def identifier(self, table=False):
        name = self.take().strip(QUOTE)
        quoted(name)
        if table and name.casefold().startswith("swarm_"):
            raise ValueError("不允许访问 GPTBot 内部表")
        return name

    def integer(self, low, high):
        item = self.take()
        if not item.isdigit() or len(item) > 5 or not low <= int(item) <= high:
            raise ValueError("字段长度或精度不在允许范围内")
        return int(item)

    def string(self):
        value = self.take()
        if not value.startswith("'") or re.search(
            r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]", value
        ):
            raise ValueError("仅支持普通引号内文字")
        return value

    def column(self, nullable=False):
        name = self.identifier()
        dtype = self.take().upper()
        result = [quoted(name), dtype]
        if dtype in ("VARCHAR", "CHAR"):
            self.require("(")
            result[1] += f"({self.integer(1, 255 if dtype == 'CHAR' else 4096)})"
            self.require(")")
        elif dtype in ("DECIMAL", "NUMERIC"):
            self.require("(")
            digits = self.integer(1, 65)
            decimals = self.integer(0, min(digits, 30)) if self.accept(",") else 0
            self.require(")")
            result[1] = f"DECIMAL({digits},{decimals})"
        elif dtype not in SIMPLE:
            raise ValueError("不支持该字段类型，请使用常规 MySQL 标量类型")
        if dtype in INTEGER | {"DECIMAL", "NUMERIC"} and self.accept("UNSIGNED"):
            result.append("UNSIGNED")
        if not nullable and self.accept("NOT"):
            self.require("NULL")
            result.append("NOT NULL")
        elif self.accept("NULL") or nullable:
            result.append("NULL")
        if self.accept("DEFAULT"):
            if self.accept("NULL"):
                value = "NULL"
            elif nullable:
                raise ValueError("已有表仅允许新增可空且默认值为 NULL 的字段")
            elif dtype in {"DATETIME", "TIMESTAMP"} and self.accept("CURRENT_TIMESTAMP"):
                value = "CURRENT_TIMESTAMP"
                if self.accept("("):
                    self.require(")")
            elif re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,10})?", self.peek()):
                value = self.take()
            else:
                value = self.string()
            result.append("DEFAULT " + value)
        if not nullable and dtype in INTEGER and self.accept("AUTO_INCREMENT"):
            result.append("AUTO_INCREMENT")
        if not nullable and self.accept("PRIMARY"):
            self.require("KEY")
            result.append("PRIMARY KEY")
        elif not nullable and self.accept("UNIQUE"):
            self.accept("KEY")
            result.append("UNIQUE")
        if self.accept("COMMENT"):
            result.append("COMMENT " + self.string())
        return name, " ".join(result)

    def index_columns(self):
        self.require("(")
        fields = [self.identifier()]
        while self.accept(","):
            fields.append(self.identifier())
        if len(fields) > 12 or len(set(i.casefold() for i in fields)) != len(fields):
            raise ValueError("索引列重复或过多")
        self.require(")")
        return fields, "(" + ", ".join(map(quoted, fields)) + ")"

    def create(self):
        if self.accept("IF"):
            self.require("NOT")
            self.require("EXISTS")
        table = self.identifier(True)
        self.require("(")
        fields = set()
        used = set()
        items = []
        while True:
            key = ""
            if self.accept("PRIMARY"):
                self.require("KEY")
                key = "PRIMARY KEY"
            elif self.accept("UNIQUE"):
                if not self.accept("KEY"):
                    self.accept("INDEX")
                key = "UNIQUE KEY"
            elif self.accept("INDEX") or self.accept("KEY"):
                key = "KEY"
            if key:
                if key != "PRIMARY KEY" and self.peek() != "(":
                    key += " " + quoted(self.identifier())
                cols, expr = self.index_columns()
                used.update(n.casefold() for n in cols)
                items.append(key + " " + expr)
            else:
                name, definition = self.column()
                if name.casefold() in fields:
                    raise ValueError("同一字段不能定义多次")
                fields.add(name.casefold())
                items.append(definition)
            if not self.accept(","):
                break
        self.require(")")
        if not 1 <= len(fields) <= 80 or not used.issubset(fields):
            raise ValueError("字段数量或索引列无效")
        if self.accept("ENGINE"):
            self.accept("=")
            self.require("INNODB")
        self.accept("DEFAULT")
        if self.accept("CHARSET") or self.accept("CHARACTER"):
            self.accept("SET")
            self.accept("=")
            self.require("UTF8MB4")
        suffix = ""
        if self.accept("COMMENT"):
            self.accept("=")
            suffix = " COMMENT=" + self.string()
        sql = (
            "CREATE TABLE "
            + quoted(table)
            + " (\n  "
            + ",\n  ".join(items)
            + "\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            + suffix
        )
        return Statement(
            "create",
            table,
            sql,
            f"新建空表 {table}，包含 {len(fields)} 个字段。如果表已存在则停止。",
        )

    def parse(self):
        if self.accept("SHOW"):
            if self.accept("TABLES"):
                return Statement("tables", "", "SHOW TABLES", "仅返回当前库的表名。")
            if self.accept("CREATE"):
                self.require("TABLE")
                kind, prefix = "schema", "SHOW CREATE TABLE "
            elif self.accept("COLUMNS"):
                self.require("FROM")
                kind, prefix = "columns", "DESCRIBE "
            else:
                if not self.accept("INDEXES"):
                    self.require("INDEX")
                self.require("FROM")
                kind, prefix = "indexes", "SHOW INDEX FROM "
            name = self.identifier(True)
            return Statement(kind, name, prefix + quoted(name), "只读表结构。")
        if self.accept("DESCRIBE") or self.accept("DESC"):
            name = self.identifier(True)
            return Statement("columns", name, "DESCRIBE " + quoted(name), "只读字段信息。")
        if self.accept("SELECT"):
            for item in ("COUNT", "(", "*", ")", "FROM"):
                self.require(item)
            name = self.identifier(True)
            return Statement(
                "count", name, "SELECT COUNT(*) FROM " + quoted(name), "只返回记录总数。"
            )
        if self.accept("CREATE"):
            if self.accept("TABLE"):
                return self.create()
            self.require("INDEX")
            key = self.identifier()
            self.require("ON")
            name = self.identifier(True)
            _, cols = self.index_columns()
            if self.accept("ALGORITHM"):
                self.require("=")
                self.require("INPLACE")
                self.require("LOCK")
                self.require("=")
                self.require("NONE")
            return Statement(
                "index",
                name,
                f"CREATE INDEX {quoted(key)} ON {quoted(name)} {cols} ALGORITHM=INPLACE LOCK=NONE",
                f"为 {name} 新增普通索引 {key}。可能扫描全表、使用额外磁盘和短暂持锁。",
                key,
            )
        if self.accept("ALTER"):
            self.require("TABLE")
            name = self.identifier(True)
            self.require("ADD")
            self.accept("COLUMN")
            key, definition = self.column(nullable=True)
            if self.accept(","):
                self.require("ALGORITHM")
                self.require("=")
                self.require("INSTANT")
            return Statement(
                "column",
                name,
                f"ALTER TABLE {quoted(name)} ADD COLUMN {definition}, ALGORITHM=INSTANT",
                f"向 {name} 新增可空列 {key}，不回填存量数据。不支持即时添加时停止。",
                key,
            )
        raise ValueError(SUPPORTED)


def parse(sql):
    parser = Parser(sql)
    statement = parser.parse()
    parser.accept(";")
    if parser.peek():
        raise ValueError(SUPPORTED)
    return statement
