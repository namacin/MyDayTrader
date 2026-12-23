"""settings.py 테스트: settings.toml 의 [env_files] 절이 가리키는 파일 두 개(증권사 키, 데이터베이스)를 읽는지 본다."""

import tempfile
import unittest
from pathlib import Path

from mydaytrader.settings import flat, load, save_broker


class LoadEnvTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "project"
        self.dir.mkdir()
        self.file = self.dir / "settings.toml"
        (self.dir.parent / ".key_env").write_text('# 주석\nMDT_TEST_KEY="up"\n\n', encoding="utf-8")
        (self.dir / "keys.env").write_text("MDT_TEST_KEY=named\n", encoding="utf-8")

    def test_location(self):
        # 설정 파일이 없거나 [env_files] 절·broker 줄이 없으면 한 단계 위의 .key_env
        self.assertEqual(load(self.file).env["MDT_TEST_KEY"], "up")
        for text, expected in (("", "up"), ("[env_files]\n", "up"), ('[env_files]\nbroker = "keys.env"\n', "named"), (f'[env_files]\nbroker = "{self.dir / "keys.env"}"\n', "named")):
            self.file.write_text(text, encoding="utf-8")
            self.assertEqual(load(self.file).env["MDT_TEST_KEY"], expected, text)

    def test_missing_env_and_bad_settings(self):
        self.file.write_text('[env_files]\nbroker = "none/.env"\n', encoding="utf-8")
        conf = load(self.file); path, env = conf.broker_env_file, conf.env  # .env 가 없어도 죽지 않는다
        self.assertEqual(path, self.dir / "none/.env")
        self.assertNotIn("MDT_TEST_KEY", env)
        for bad in ("[env_files]\nbroker = 1\n", '[env_files]\nbroker = ""\n', "[env_files]\nbroker = \n", "[env_files]\nsys = 1\n", "env_files = 1\n"):
            self.file.write_text(bad, encoding="utf-8")
            with self.assertRaises(ValueError, msg=bad):
                load(self.file)

    def test_database(self):
        self.assertIsNone(load(self.file).database)  # 기본 위치(이 폴더의 .sys_env)에 파일이 없다
        (self.dir.parent / ".key_env").write_text("DB_HOST=wrong.test\n", encoding="utf-8")
        self.assertIsNone(load(self.file).database)  # 증권사 키 파일에 적힌 DB_ 값은 읽지 않는다
        (self.dir / ".sys_env").write_text("DB_HOST=db.test\nDB_USER=me\nDB_PASSWORD=s3cret\nDB_NAME=trade\n", encoding="utf-8")
        conf = load(self.file)
        self.assertEqual(conf.database, {"host": "db.test", "port": 3306, "user": "me", "password": "s3cret", "name": "trade",
                                         "ohlcv_name": "trade"})  # port 기본 3306, 시세 DB 이름이 없으면 주문 DB 와 같다
        (self.dir / ".sys_env").write_text("DB_HOST=db.test\nDB_NAME=trade\nDB_OHLCV_NAME=prices\n", encoding="utf-8")
        self.assertEqual(load(self.file).database["ohlcv_name"], "prices")  # 시세 DB 를 따로 적으면 그 이름
        (self.dir / ".sys_env").write_text("DB_HOST=db.test\nDB_USER=me\nDB_PASSWORD=s3cret\nDB_NAME=trade\n", encoding="utf-8")
        conf = load(self.file)
        self.assertNotEqual(conf.env.get("DB_HOST"), "db.test")  # 증권사 키 쪽에 섞이지 않는다
        self.assertNotIn("s3cret", repr(conf))  # 출력해도 비밀번호가 찍히지 않는다
        (self.dir / "db.env").write_text("DB_HOST=other.test\nDB_PORT=3307\n", encoding="utf-8")
        self.file.write_text('[env_files]\nsys = "db.env"\n', encoding="utf-8")
        database = load(self.file).database
        self.assertEqual((database["host"], database["port"]), ("other.test", 3307))  # 위치를 바꾸면 그 파일을 읽는다
        for bad in ("0", "70000", "abc"):
            (self.dir / "db.env").write_text(f"DB_PORT={bad}\n", encoding="utf-8")
            with self.assertRaises(ValueError, msg=bad):
                load(self.file)

    def test_save_broker(self):
        save_broker("kiwoom", self.file)  # 파일이 없으면 만든다
        self.assertEqual(flat(self.file), {"broker.name": "kiwoom"})
        self.file.write_text('[env_files]\nsys = "db.env"\n\n[market]\nopen = "09:00"\n', encoding="utf-8")
        save_broker("kiwoom", self.file)  # 절이 없으면 끝에 더하고, 있던 내용은 그대로 둔다
        self.assertEqual(flat(self.file), {"market.open": "09:00", "broker.name": "kiwoom"})
        self.assertEqual(load(self.file).sys_env_file, self.dir / "db.env")
        before = self.file.read_text(encoding="utf-8")
        save_broker("kiwoom", self.file)  # 이미 같은 값이면 다시 쓰지 않는다(절이 두 번 생기면 TOML 오류다)
        self.assertEqual(self.file.read_text(encoding="utf-8"), before)
        for bad in ('[broker]\nname = "kis"\n', "[broker]\n", "broker = 1\n", "[broker\n"):  # 다른 내용의 절·문법 오류는 고쳐 쓰지 않고 알린다
            self.file.write_text(bad, encoding="utf-8")
            with self.assertRaises(ValueError, msg=bad):
                save_broker("kiwoom", self.file)
            self.assertEqual(self.file.read_text(encoding="utf-8"), bad)


if __name__ == "__main__":
    unittest.main()
