"""Prueba de carga de ScoreMaster (2026-12-29): varios directores piden a la vez una propuesta de ensayo mientras otro
usuario navega. Mide cuánto tarda cada propuesta y cuánto tarda la app en responder a quien solo navega.

Nunca contra la app desplegada ni contra su base: se lanza contra un servidor local con los recursos de Render
(0,1 CPU y 512 MB), por ejemplo la imagen Docker con `--cpus 0.1 --memory 512m`. Ver docs/ESCALABILIDAD.md.

  # 1. Preparar cuentas y obras con un servidor local sin límites (las obras quedan preparadas en la base)
  python scripts/prueba_carga.py preparar --url http://127.0.0.1:8010 --directores 4 --cuentas /tmp/cuentas.json
  # 2. Medir contra el servidor limitado, sobre la misma base
  python scripts/prueba_carga.py medir --url http://127.0.0.1:8011 --cuentas /tmp/cuentas.json

  # Los músicos de una banda abriendo a la vez «Mi parte» y su partitura (el día que el director comparte el concierto)
  python scripts/prueba_carga.py preparar-musicos --url http://127.0.0.1:8010 --musicos 40 --cuentas /tmp/musicos.json
  python scripts/prueba_carga.py medir-musicos --url http://127.0.0.1:8011 --cuentas /tmp/musicos.json
"""
import argparse
import json
import statistics
import threading
import time
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parent.parent
WORKS = ["marcha-de-la-plaza.musicxml", "andante-y-danza.musicxml"]
TIMEOUT = httpx.Timeout(900.0)


def _client(url: str, account: dict = None) -> httpx.Client:
    client = httpx.Client(base_url=url, timeout=TIMEOUT, trust_env=False)
    if account:
        client.cookies.set(account["cookie_name"], account["cookie"])
        client.headers["X-CSRF-Token"] = account["csrf"]
    return client


def proposal(client: httpx.Client, work_ids: list) -> dict:
    """The proposal, whether the server answers it at once (200) or in turn (202 and /plan-jobs)."""
    response = client.post("/rehearsals/proposal", json={"work_ids": work_ids, "duration_minutes": 90})
    response.raise_for_status()
    job = response.json()
    if response.status_code == 200:
        return job
    while job["state"] in ("waiting", "running"):
        time.sleep(1.5)
        job = client.get("/plan-jobs/" + job["id"]).json()
    if job["state"] != "done":
        raise RuntimeError(job.get("error"))
    return job["result"]


def prepare(url: str, directors: int, path: Path) -> None:
    accounts = []
    for number in range(directors + 1):
        client = _client(url)
        email = "carga-{}-{}@banda.test".format(number, uuid4().hex[:6])
        answer = client.post("/auth/register", json={"email": email, "password": "una contraseña larga",
                                                     "display_name": "Carga {}".format(number)})
        answer.raise_for_status()
        client.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
        work_ids = []
        for name in WORKS:
            analysed = client.post("/analyze", files={"file": (name, (ROOT / "demo" / name).read_bytes(), "application/xml")},
                                   data={"total_minutes": "90"})
            analysed.raise_for_status()
            work_ids.append(analysed.json()["work_id"])
        proposal(client, work_ids)   # the works' models are prepared and saved now, not during the measurement
        [(cookie_name, cookie)] = [(name, value) for name, value in client.cookies.items()]
        accounts.append({"email": email, "cookie_name": cookie_name, "cookie": cookie,
                         "csrf": client.headers["X-CSRF-Token"], "work_ids": work_ids})
        print("Cuenta preparada:", email)
    path.write_text(json.dumps(accounts))


def measure(url: str, path: Path, browse_seconds: float) -> dict:
    accounts = json.loads(path.read_text())
    browser, directors = accounts[0], accounts[1:]
    durations, browsing, failures = [], [], []
    stop = threading.Event()

    def direct(account):
        client = _client(url, account)
        started = time.monotonic()
        try:
            proposal(client, account["work_ids"])
            durations.append(time.monotonic() - started)
        except Exception as error:   # noqa: BLE001 - counted, not hidden
            failures.append(type(error).__name__)

    def browse():
        client = _client(url, browser)
        while not stop.is_set():
            started = time.monotonic()
            response = client.get("/works")
            if response.status_code == 200:
                browsing.append(time.monotonic() - started)
            else:
                failures.append("works {}".format(response.status_code))
            time.sleep(0.5)

    # Alone first: what a single proposal and a single page take with nobody else.
    browse_alone = []
    client = _client(url, browser)
    for _ in range(5):
        started = time.monotonic()
        client.get("/works").raise_for_status()
        browse_alone.append(time.monotonic() - started)
    started = time.monotonic()
    proposal(_client(url, directors[0]), directors[0]["work_ids"])
    alone = time.monotonic() - started

    watcher = threading.Thread(target=browse)
    watcher.start()
    threads = [threading.Thread(target=direct, args=(account,)) for account in directors]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    total = time.monotonic() - started
    time.sleep(browse_seconds)
    stop.set()
    watcher.join()

    result = {
        "directores_a_la_vez": len(directors),
        "propuesta_sola_s": round(alone, 1),
        "pagina_sola_mediana_s": round(statistics.median(browse_alone), 2),
        "propuestas_s": sorted(round(value, 1) for value in durations),
        "todas_las_propuestas_s": round(total, 1),
        "pagina_con_carga_mediana_s": round(statistics.median(browsing), 2) if browsing else None,
        "pagina_con_carga_p95_s": round(sorted(browsing)[int(0.95 * (len(browsing) - 1))], 2) if browsing else None,
        "pagina_con_carga_max_s": round(max(browsing), 2) if browsing else None,
        "fallos": failures,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


INSTRUMENTS = ["flute", "oboe", "clarinet.bb", "clarinet.bb", "saxophone.alto", "trumpet.bb", "horn.f", "trombone.tenor",
               "euphonium", "tuba"]


def _register(url: str, email: str) -> httpx.Client:
    client = _client(url)
    answer = client.post("/auth/register", json={"email": email, "password": "una contraseña larga", "display_name": email[:20]})
    answer.raise_for_status()
    client.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
    return client


def _saved(client: httpx.Client, email: str) -> dict:
    [(cookie_name, cookie)] = [(name, value) for name, value in client.cookies.items()]
    return {"email": email, "cookie_name": cookie_name, "cookie": cookie, "csrf": client.headers["X-CSRF-Token"]}


def prepare_musicians(url: str, musicians: int, path: Path) -> None:
    from datetime import date, timedelta
    tag = uuid4().hex[:6]
    director = _register(url, "director-{}@banda.test".format(tag))
    band = director.post("/bands", json={"name": "Banda de carga", "profile": {key: 4 for key in set(INSTRUMENTS)}})
    band.raise_for_status()
    work_ids = []
    for name in WORKS:
        analysed = director.post("/analyze", files={"file": (name, (ROOT / "demo" / name).read_bytes(), "application/xml")})
        analysed.raise_for_status()
        work_ids.append(analysed.json()["work_id"])
    director.post("/concerts", json={"title": "Concierto de carga", "date": (date.today() + timedelta(days=30)).isoformat(),
                                     "work_ids": work_ids, "band_id": band.json()["id"]}).raise_for_status()
    accounts = []
    for number in range(musicians):
        email = "musico-{}-{}@banda.test".format(number, tag)
        director.post("/bands/{}/musicians".format(band.json()["id"]),
                      json={"email": email, "instrument": INSTRUMENTS[number % len(INSTRUMENTS)],
                            "part_number": 1 + number % 2}).raise_for_status()
        accounts.append(_saved(_register(url, email), email))
    path.write_text(json.dumps(accounts))
    print("Músicos preparados:", len(accounts))


def measure_musicians(url: str, path: Path, rounds: int) -> dict:
    """Each musician opens «Mi parte», then the score of each work, as the app does; then once more with the browser's
    copy (If-None-Match), as on a second visit."""
    accounts = json.loads(path.read_text())
    latencies, received, failures = [], [0], []
    lock = threading.Lock()

    def musician(account):
        client = _client(url, account)
        tags = {}
        for _ in range(rounds):
            for request in ["/me/concerts", "files"]:
                paths = [request]
                if request == "files":
                    concerts = client.get("/me/concerts").json()["concerts"]
                    paths = ["/me/concerts/{}/works/{}/file".format(item["concert_id"], work["work_id"])
                             for item in concerts for work in item["works"]]
                for target in paths:
                    headers = {"If-None-Match": tags[target]} if target in tags else {}
                    started = time.monotonic()
                    response = client.get(target, headers=headers)
                    elapsed = time.monotonic() - started
                    with lock:
                        if response.status_code in (200, 304):
                            latencies.append(elapsed)
                            received[0] += len(response.content)
                        else:
                            failures.append("{} {}".format(target.split("/")[-1], response.status_code))
                    if response.headers.get("etag"):
                        tags[target] = response.headers["etag"]

    threads = [threading.Thread(target=musician, args=(account,)) for account in accounts]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    total = time.monotonic() - started
    ordered = sorted(latencies)
    result = {"musicos_a_la_vez": len(accounts), "peticiones": len(latencies), "total_s": round(total, 1),
              "peticiones_por_s": round(len(latencies) / total, 1), "mediana_s": round(statistics.median(ordered), 2),
              "p95_s": round(ordered[int(0.95 * (len(ordered) - 1))], 2), "max_s": round(ordered[-1], 2),
              "mb_recibidos": round(received[0] / 1e6, 1), "fallos": failures[:10]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paso", choices=("preparar", "medir", "preparar-musicos", "medir-musicos"))
    parser.add_argument("--url", required=True)
    parser.add_argument("--cuentas", type=Path, required=True)
    parser.add_argument("--directores", type=int, default=4)
    parser.add_argument("--musicos", type=int, default=40)
    parser.add_argument("--rondas", type=int, default=2, help="veces que cada músico abre su parte y sus obras")
    parser.add_argument("--espera", type=float, default=2.0, help="segundos navegando tras la última propuesta")
    args = parser.parse_args()
    if "onrender.com" in args.url:
        parser.error("La prueba de carga no se lanza contra la app desplegada.")
    if args.paso == "preparar":
        prepare(args.url, args.directores, args.cuentas)
    elif args.paso == "medir":
        measure(args.url, args.cuentas, args.espera)
    elif args.paso == "preparar-musicos":
        prepare_musicians(args.url, args.musicos, args.cuentas)
    else:
        measure_musicians(args.url, args.cuentas, args.rondas)


if __name__ == "__main__":
    main()
