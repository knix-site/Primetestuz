"""Offline regression check. Run from project root, in a new process."""

import os, tempfile, random, asyncio, json
from pathlib import Path
from unittest.mock import patch

for env in list(os.environ):
    if env.lower().endswith("_proxy"):
        os.environ.pop(env)
tmp = tempfile.TemporaryDirectory()
os.environ.update(DB_PATH=tmp.name + "/demo.db", BOT_TOKEN="123:demo")
import prime_mock as m
from prime_mock import host, rt

assert Path(host.DB_PATH).parent == Path(tmp.name)
m.install()
host.is_admin = lambda uid: uid == 900
assert any(row[0].text == m.MENU for row in host.admin_keyboard().keyboard)
with patch.object(host.Application, "run_polling", autospec=True) as run:
    host.run_bot()
    app = run.call_args.args[0]
    assert -5 in app.handlers and app.post_init
client = host.app.test_client()
rng = random.Random(99)
keys = {i: "A" if i.isdigit() else "5" for i in rt.ITEMS}
with rt._db() as c:
    test, _ = rt.create_test(c, "36-MOCK", keys)
    t = test["id"]
    normal, _ = rt.create_test(c, "Normal", keys)
    assert rt.submit_answers(c, normal, 999, keys)["raw"] == 55
mask = sum(
    1 << (j - 1)
    for j in [7, 9, 15, 18, 24, 25, 26, 27, 28, 29, 30, 31, 32, 40, 41, 44, 45]
)
m.screen(900, f"open:{t}:{mask}:W")


def reject(uid):
    try:
        m.screen(uid, f"end:{t}")
    except ValueError:
        return
    raise AssertionError("unauthorized/duplicate close")


reject(901)
url = f"/rasch/api/{t}/submit"
for j in range(1, 84):
    key = host.save_user(
        j,
        ["Madina", "Sardor", "Aziza", "Akmal", "Kamola"][j % 5],
        (
            "Yakubov"
            if j == 1
            else "Karim Rahim Salim Olim Qodir Azim Ismoil Nazar Alim Ortiq Hamid Ergashev Mirza Umar Sharip Yoqub Sobir Mahmud".split()[
                j // 5
            ].replace(
                "Ergashev", "Ergash"
            )
            + ("ov" if j % 5 in (1, 3) else "ova")
        ),
        ["Navoiy", "Toshkent", "Xiva"][j % 3],
    )
    prob = rng.uniform(0.35, 0.96)
    if j == 1:
        prob = 0.80
    answers = {
        i: v if rng.random() < prob else ("B" if i.isdigit() else "2")
        for i, v in keys.items()
        if rng.random() < 0.98
    }
    data = dict(tg_id=j, key=key, tc=test["access_code"], answers=answers)
    response = client.post(url, json=data)
    assert response.json == {"ok": True, "result": {"pending": True}}, response.data[
        :300
    ]
assert client.post(url, json=data).json == response.json
page = client.get(
    f"/rasch/test/{t}", query_string={k: v for k, v in data.items() if k != "answers"}
)
assert b"if(res.pending)" in page.data, page.data[:200]
with rt._db() as c:
    assert not m.expired(m.exam(c, t))
    r, s = m.calculate(c, dict(m.exam(c, t)) | {"mode": "R"})
    assert all(
        a["score"] >= b["score"]
        for a, b in zip(
            sorted(r, key=lambda x: -x["raw"]), sorted(r, key=lambda x: -x["raw"])[1:]
        )
    )
reject(901)
msg, _ = m.screen(900, f"end:{t}")
assert "Yakunlandi" in msg
assert client.post(url, json=data).status_code == 409
assert client.post(f"/rasch/api/{t}/save", json=data).status_code == 409
reject(900)
with rt._db() as c:
    assert c.execute("SELECT count(*) FROM pm_jobs").fetchone()[0] == 167
    s = json.loads(m.exam(c, t)["stats"])
    assert abs(sum(i["w"] for i in s) - 75) < 1e-7 and len(s) == 55
    assert (
        min(s, key=lambda x: x["correct"])["w"]
        > max(s, key=lambda x: x["correct"])["w"]
    )
    assert c.execute("SELECT title FROM tests").fetchone()[0] == "41-test"
    assert sum(x["answered"] for x in s) < 83 * 55
    assert not m.exam(c, normal["id"])
    try:
        rt._submit(c, test, 10000, keys)
    except m.Closed:
        pass
    else:
        raise AssertionError("late bot submission")


class Fake:
    async def send_document(self, chat_id, document, **kwargs):
        if chat_id == 3 and not getattr(self.__class__, "failed", False):
            self.__class__.failed = True
            raise m.Forbidden("simulated")
        assert document.startswith(b"%PDF")
        if chat_id in (900, 1):
            Path(
                "Admin_namuna.pdf" if chat_id == 900 else "Sertifikat_namuna.pdf"
            ).write_bytes(document)

    async def send_message(self, chat_id, text):
        assert text.count("• Savol") == 55 and len(text) < 4096
        if chat_id == 1:
            Path("Xabar_namuna.txt").write_text(text)


async def test_queue():
    for _ in range(167):
        assert await m.deliver(Fake()) == 0.1
    assert await m.deliver(Fake()) == 1
    m.screen(900, f"retry:{t}")
    assert await m.deliver(Fake()) == 0.1
    assert await m.deliver(Fake()) == 1


asyncio.run(test_queue())
with rt._db() as c:
    assert (
        c.execute("SELECT count(*) FROM pm_jobs WHERE state='sent'").fetchone()[0]
        == 167
    )
print("OK: 83 users, 55 items, 167 simulated deliveries")

with rt._db() as c:
    late, _ = rt.create_test(c, "late", keys)
    tid = late["id"]
    m.start(c, tid, 900, 0, "R")
    c.execute("UPDATE pm_exam SET started=started-10801 WHERE tid=?", (tid,))
assert client.post(f"/rasch/api/{tid}/submit", json=dict(data,tc=late["access_code"])).status_code == 409
assert "Yakunlandi" in m.screen(900,f"end:{tid}")[0]
print("OK: early close, deadline, late close, owner and duplicate guards")
