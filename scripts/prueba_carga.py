"""Prueba de carga de ScoreMaster (2026-12-29): varios directores piden a la vez una propuesta de ensayo mientras otro
usuario navega. Mide cuánto tarda cada propuesta y cuánto tarda la app en responder a quien solo navega.

Nunca contra la app desplegada ni contra su base: se lanza contra un servidor local con los recursos de Render
(0,1 CPU y 512 MB), por ejemplo la imagen Docker con `--cpus 0.1 --memory 512m`. Ver docs/ESCALABILIDAD.md.

  # 1. Preparar cuentas y obras con un servidor local sin límites (las obras quedan preparadas en la base)
  python scripts/prueba_carga.py preparar --url http://127.0.0.1:8010 --directores 4 --cuentas /tmp/cuentas.json
  # 2. Medir contra el servidor limitado, sobre la misma base
  python scripts/prueba_carga.py medir --url http://127.0.0.1:8011 --cuentas /tmp/cuentas.json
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


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paso", choices=("preparar", "medir"))
    parser.add_argument("--url", required=True)
    parser.add_argument("--cuentas", type=Path, required=True)
    parser.add_argument("--directores", type=int, default=4)
    parser.add_argument("--espera", type=float, default=2.0, help="segundos navegando tras la última propuesta")
    args = parser.parse_args()
    if "onrender.com" in args.url:
        parser.error("La prueba de carga no se lanza contra la app desplegada.")
    if args.paso == "preparar":
        prepare(args.url, args.directores, args.cuentas)
    else:
        measure(args.url, args.cuentas, args.espera)


if __name__ == "__main__":
    main()
