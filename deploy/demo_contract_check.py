#!/usr/bin/env python3
"""Mega PoC vitrini: demo paketi sözleşme denetimi (yalnız stdlib, tek dosya; projeler kopyalayıp CI'da koşabilir).

Kullanım:
  python3 sozlesme.py demo/                            # `docker compose config` ile denetler
  python3 sozlesme.py demo/ --config-json cfg.json     # docker'sız: hazır `docker compose config --format json` çıktısı
Çıkış kodu 0: sözleşmeye uygun · 1: ihlal (her ihlal bir satır) · 2: kullanım hatası.
Sözleşmenin metni SOZLESME.md'dedir. Yürütücü (yurutucu.py) her kurulumdan önce aynı denetimi, compose'u yalnız demo
dizinini gören ağsız bir konteynerde çalıştırarak yapar.

Denetim izin listesidir: burada sayılmayan compose anahtarı ihlaldir. compose iki kez okunur: değişkenler açılmış
(yollar ve değerler) ve açılmamış (env_file yolları; açılmış çıktıda env_file dosyanın içeriğiyle değişir).
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

MANIFEST = "demo.json"
COMPOSE = "compose.yml"
MANIFEST_KEYS = {"ad", "aciklama", "servis", "port", "saglik", "model"}
SAMPLE_ENV = {"DEMO_TABAN": "/poc/ornek/", "LLMDAP_URL": "http://llmdap.invalid:8787"}
SAMPLE_PROJECT = "poc-ornek"
BASE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

TOP_KEYS = {"name", "services", "networks"}
SERVICE_KEYS = {"image", "build", "command", "entrypoint", "environment", "env_file", "working_dir", "user",
                "healthcheck", "depends_on", "restart", "labels", "expose", "tmpfs", "read_only", "stop_grace_period",
                "stop_signal", "init", "shm_size", "ulimits", "volumes", "networks", "hostname", "domainname", "tty",
                "stdin_open", "pull_policy", "platform", "mem_limit", "mem_reservation", "memswap_limit", "cpus",
                "cpu_shares", "pids_limit", "cap_drop", "profiles", "scale", "deploy", "privileged", "links",
                "attach", "extra_hosts", "annotations"}
BUILD_KEYS = {"context", "dockerfile", "dockerfile_inline", "args", "target", "labels", "pull", "no_cache",
              "shm_size", "extra_hosts", "platforms", "network"}
DEPLOY_KEYS = {"resources", "replicas", "restart_policy", "labels"}
MAX_SERVICES = 3          # her konteynerin ana makinede dilim dışı payı (shim, günlük, durum dizini) var
SERVICE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,30}$")   # imaj adı poc-<id>-<servis> olur


class SozlesmeHatasi(Exception):
    pass


def manifest_errors(m):
    if not isinstance(m, dict):
        return [f"{MANIFEST}: bir JSON nesnesi olmalı"]
    errs = [f"{MANIFEST}: '{k}' eksik" for k in ("ad", "aciklama", "servis")
            if not isinstance(m.get(k), str) or not m[k].strip()]
    if isinstance(m.get("aciklama"), str) and ("\n" in m["aciklama"] or len(m["aciklama"]) > 140):
        errs.append(f"{MANIFEST}: 'aciklama' tek satır ve en çok 140 karakter olmalı")
    port = m.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        errs.append(f"{MANIFEST}: 'port' 1-65535 arası bir tamsayı olmalı (servisin konteyner içindeki portu)")
    health = m.get("saglik", "")
    if not isinstance(health, str) or health.startswith("/") or "://" in health or ".." in health.split("/"):
        errs.append(f"{MANIFEST}: 'saglik' taban yola göreli bir yol olmalı (ör. \"saglik\")")
    if "model" in m and not isinstance(m["model"], bool):
        errs.append(f"{MANIFEST}: 'model' true ya da false olmalı")
    errs += [f"{MANIFEST}: bilinmeyen alan '{k}'" for k in sorted(set(m) - MANIFEST_KEYS)]
    return errs


def _inside(path, root):
    real = os.path.realpath(path)
    return real == root or real.startswith(root + os.sep)


def _volume_errors(where, v, root):
    """Kalıcı birim yok (disk büyümesin): yalnız demo dizininden salt okunur bağlama ve tmpfs (bellek sınırına dahil)."""
    kind = v.get("type")
    if kind == "bind":
        errs = []
        if not _inside(v.get("source") or "/", root):
            errs.append(f"{where}: demo dizini dışından bağlama kullanılamaz ({v.get('source')})")
        if v.get("read_only") is not True:
            errs.append(f"{where}: bağlama salt okunur olmalı ({v.get('target')}: ...:ro)")
        if set(v.get("bind") or {}) - {"create_host_path"}:
            errs.append(f"{where}: bağlama seçenekleri kullanılamaz ({v.get('target')})")
        return errs
    if kind == "tmpfs":
        return []
    if kind == "volume":
        return [f"{where}: kalıcı birim kullanılamaz ({v.get('target')}); yazılabilir yer için tmpfs"]
    return [f"{where}: '{kind}' türü birim kullanılamaz"]


def _service_errors(name, s, root):
    where = f"{COMPOSE}: '{name}' servisi"
    errs = [f"{where}: '{k}' kullanılamaz" for k in sorted(set(s) - SERVICE_KEYS)]
    if s.get("privileged"):
        errs.append(f"{where}: privileged kullanılamaz")
    build = s.get("build")
    if not build:
        errs.append(f"{where}: demo dizininden derlenmeli (build); hazır imaj gerekiyorsa Dockerfile'da FROM ile")
    if isinstance(build, dict):
        errs += [f"{where}: build.{k} kullanılamaz" for k in sorted(set(build) - BUILD_KEYS)]
        if build.get("network") not in (None, "default"):
            errs.append(f"{where}: build.network kullanılamaz")
        context = build.get("context") or root
        if not _inside(context, root):
            errs.append(f"{where}: build.context demo dizini içinde olmalı ({context})")
        dockerfile = build.get("dockerfile")
        if dockerfile and not _inside(os.path.join(context, dockerfile), root):
            errs.append(f"{where}: build.dockerfile demo dizini içinde olmalı ({dockerfile})")
    deploy = s.get("deploy") or {}
    errs += [f"{where}: deploy.{k} kullanılamaz" for k in sorted(set(deploy) - DEPLOY_KEYS)]
    if s.get("scale") not in (None, 1) or deploy.get("replicas") not in (None, 1):
        errs.append(f"{where}: scale ve deploy.replicas 1'den başka olamaz")
    reservations = (deploy.get("resources") or {}).get("reservations") or {}
    if set(reservations) - {"cpus", "memory"}:
        errs.append(f"{where}: GPU ya da aygıt ayırma kullanılamaz")
    for net, opts in (s.get("networks") or {}).items():
        if net != "default" or set(opts or {}) - {"aliases"}:
            errs.append(f"{where}: yalnız varsayılan ağ, seçeneksiz kullanılabilir")
    if any(str(k).startswith("com.docker.") for k in s.get("labels") or {}):
        errs.append(f"{where}: com.docker.* etiketleri kullanılamaz")
    for v in s.get("volumes") or []:
        errs += _volume_errors(where, v, root)
    return errs


def compose_errors(cfg, manifest, demo_dir, project=SAMPLE_PROJECT):
    """Değişkenleri açılmış `docker compose config` çıktısının denetimi."""
    root = os.path.realpath(demo_dir)
    errs = [f"{COMPOSE}: '{k}' kullanılamaz" for k in sorted(set(cfg) - TOP_KEYS) if not k.startswith("x-")]
    services = cfg.get("services") or {}
    if not services:
        errs.append(f"{COMPOSE}: servis yok")
    if len(services) > MAX_SERVICES:
        errs.append(f"{COMPOSE}: en çok {MAX_SERVICES} servis olabilir ({len(services)} var)")
    errs += [f"{COMPOSE}: servis adı küçük harf, rakam, '-', '_' ya da '.' olmalı ({name})"
             for name in services if not SERVICE_NAME_RE.match(name)]
    entry = manifest.get("servis") if isinstance(manifest, dict) else None
    if isinstance(entry, str) and services and entry not in services:
        errs.append(f"{COMPOSE}: {MANIFEST}'daki '{entry}' servisi yok")
    for key, net in (cfg.get("networks") or {}).items():
        net = net or {}
        if (key != "default" or set(net) - {"name", "ipam"} or net.get("ipam")
                or net.get("name", f"{project}_default") != f"{project}_default"):
            errs.append(f"{COMPOSE}: ağ tanımlanamaz; yalnız seçeneksiz varsayılan ağ kullanılır ({key})")
    for name, s in services.items():
        errs += _service_errors(name, s, root)
    return errs


def raw_errors(raw, demo_dir):
    """Değişkenleri açılmamış çıktının denetimi: env_file yolları ve açılmış çıktıda görünmeyen anahtarlar.
    env_file yolunda değişken ve isteğe bağlı (required: false) dosya yok: denetim kapalı ortamda yapıldığı için
    orada bulunmayan dosya atlanır, ana makinede ise okunurdu."""
    root = os.path.realpath(demo_dir)
    errs = []
    for name, s in (raw.get("services") or {}).items():
        where = f"{COMPOSE}: '{name}' servisi"
        errs += [f"{where}: '{k}' kullanılamaz" for k in sorted(set(s) - SERVICE_KEYS)]
        for entry in s.get("env_file") or []:
            path = (entry.get("path") if isinstance(entry, dict) else entry) or "/"
            if "$" in path or not _inside(path, root):
                errs.append(f"{where}: env_file demo dizininde, değişkensiz bir yol olmalı ({path})")
            if isinstance(entry, dict) and entry.get("required") is False:
                errs.append(f"{where}: env_file isteğe bağlı olamaz (sırları yürütücü verir)")
    return errs


def compose_config(demo_dir, env=None, project=SAMPLE_PROJECT, interpolate=True, sandbox=None, timeout=120):
    """`docker compose config` JSON'u. sandbox: compose'u yalnız demo dizinini salt okunur gören, ağsız bir
    konteynerde (bu imajla) çalıştırır; demo dosyaları dışındaki hiçbir dosya okunamaz. Ortam her iki kipte de aynıdır;
    demo dizinindeki .env okunmaz."""
    run_env = {"PATH": BASE_PATH, "HOME": str(Path.home()), **(env or SAMPLE_ENV)}
    args = ["compose", "--env-file", "/dev/null", "-f", COMPOSE, "-p", project, "config", "--format", "json"]
    if not interpolate:
        args.append("--no-interpolate")
    root = os.path.realpath(demo_dir)
    if sandbox:
        cmd = ["docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges", "--user", "65534:65534", "-v", f"{root}:{root}:ro", "-w", root,
               *[a for k, v in run_env.items() for a in ("-e", f"{k}={v}")], sandbox, "docker", *args]
        proc_env, cwd = None, None
    else:
        cmd, proc_env, cwd = ["docker", *args], run_env, root
    try:
        out = subprocess.run(cmd, cwd=cwd, env=proc_env, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SozlesmeHatasi(f"docker compose çalıştırılamadı: {e}") from None
    if out.returncode != 0:
        lines = out.stderr.strip().splitlines()
        raise SozlesmeHatasi(f"{COMPOSE} okunamadı: {lines[-1][:200] if lines else out.returncode}")
    try:
        return json.loads(out.stdout)
    except ValueError:
        raise SozlesmeHatasi(f"{COMPOSE} okunamadı: compose geçersiz çıktı verdi") from None


def check(demo_dir, env=None, project=SAMPLE_PROJECT, sandbox=None, config=None, raw=None):
    """→ (manifest ya da None, ihlal listesi, değişkenleri açılmış compose çıktısı ya da None)."""
    path = Path(demo_dir) / MANIFEST
    if not path.is_file():
        return None, [f"{MANIFEST} yok"], None
    try:
        manifest = json.loads(path.read_text())
    except ValueError as e:
        return None, [f"{MANIFEST} geçersiz JSON: {e}"], None
    errs = manifest_errors(manifest)
    if not (Path(demo_dir) / COMPOSE).is_file():
        return manifest, errs + [f"{COMPOSE} yok"], None
    try:
        cfg = config if config is not None else compose_config(demo_dir, env, project, True, sandbox)
        raw = raw if raw is not None else (cfg if config is not None
                                           else compose_config(demo_dir, env, project, False, sandbox))
    except SozlesmeHatasi as e:
        return manifest, errs + [str(e)], None
    errs += compose_errors(cfg, manifest, demo_dir, project) + raw_errors(raw, demo_dir)
    return manifest, list(dict.fromkeys(errs)), cfg


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dizin", help="demo paketi dizini (içinde demo.json ve compose.yml)")
    ap.add_argument("--config-json", help="hazır `docker compose -p poc-ornek config --format json` çıktısı")
    args = ap.parse_args(argv)
    if not Path(args.dizin).is_dir():
        print(f"dizin yok: {args.dizin}", file=sys.stderr)
        return 2
    config = json.loads(Path(args.config_json).read_text()) if args.config_json else None
    _, errs, _ = check(args.dizin, config=config)
    for err in errs:
        print(err)
    if not errs:
        print("sözleşmeye uygun")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
