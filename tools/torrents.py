"""Añade enlaces de audio es-ES a las novedades de la base de Palantir."""
import datetime as dt
import json
import re
import time
from contextlib import closing
import sqlite3

import requests
from bs4 import BeautifulSoup


SCHEMA = """CREATE TABLE IF NOT EXISTS torrents_es (
    tipo TEXT NOT NULL, tmdb INTEGER NOT NULL,
    temporada INTEGER NOT NULL, episodio INTEGER NOT NULL,
    magnet TEXT NOT NULL, archivo INTEGER NOT NULL, calidad TEXT NOT NULL,
    audio TEXT NOT NULL, fuente TEXT NOT NULL, fecha TEXT NOT NULL,
    PRIMARY KEY (tipo,tmdb,temporada,episodio,magnet,archivo)
)"""


def imdb_id(session, kind, tmdb):
    response = session.get(f'https://www.themoviedb.org/{kind}/{tmdb}',
                           params={'language': 'es-ES'}, timeout=(5, 12))
    response.raise_for_status()
    page = BeautifulSoup(response.content, 'html.parser')
    expected = 'Movie' if kind == 'movie' else 'TVSeries'
    for script in page.select('script[type="application/ld+json"]'):
        data = json.loads(script.string or '{}')
        if not isinstance(data, dict) or data.get('@type') != expected:
            continue
        for link in data.get('sameAs') or []:
            match = re.fullmatch(r'https?://(?:www\.)?imdb\.com/title/(tt[0-9]+)/?', str(link))
            if match:
                return match[1]


def spanish_links(streams):
    for stream in streams:
        if not isinstance(stream, dict) or not isinstance(stream.get('languages'), list):
            continue
        if 'es-ES' not in stream['languages']:
            continue
        digest = str(stream.get('infoHash', '')).lower()
        index = stream.get('fileIdx', -1)
        if not re.fullmatch('[a-f0-9]{40}', digest) or digest == '0' * 40:
            continue
        if type(index) is not int or not -1 <= index < 100000:
            continue
        quality = str(stream.get('quality', ''))
        if not re.fullmatch(r'[a-zA-Z0-9 ._-]{1,24}', quality):
            quality = ''
        yield 'magnet:?xt=urn:btih:' + digest, index, quality


def pending(db, day):
    start = (day - dt.timedelta(days=90)).isoformat()
    for kind, table in [('movie', 'pelis'), ('tv', 'series')]:
        rows = db.execute(f"""SELECT tmdb FROM {table} AS t
            WHERE fecha BETWEEN ? AND ?
            AND NOT EXISTS (SELECT 1 FROM enlaces_{table} AS e WHERE e.tmdb=t.tmdb)
            ORDER BY fecha DESC,tmdb""", (start, day.isoformat()))
        for tmdb, in rows:
            season = 1 if kind == 'tv' else 0
            yield kind, tmdb, season, season
    yield from db.execute("""SELECT tipo,tmdb,temporada,episodio FROM novedades.fichas
        WHERE tipo='tv' AND temporada>0 AND episodio>0 ORDER BY fecha DESC""")


def collect(current, profile, day):
    stats = dict(consultas=0, sin_imdb=0, sin_ficha=0, errores=0, enlaces=0)
    with closing(sqlite3.connect(current)) as db, requests.Session() as session:
        db.execute(SCHEMA)
        db.execute('ATTACH DATABASE ? AS novedades', (str(profile/'novedades.sqlite'),))
        ids = {}
        records = []
        failures = 0
        for key in dict.fromkeys(pending(db, day)):
            kind, tmdb, season, episode = key
            if db.execute("""SELECT 1 FROM torrents_es WHERE tipo=? AND tmdb=?
                          AND temporada=? AND episodio=? LIMIT 1""", key).fetchone():
                continue
            try:
                time.sleep(0.35)
                if (kind, tmdb) not in ids:
                    ids[kind, tmdb] = imdb_id(session, kind, tmdb)
                imdb = ids[kind, tmdb]
                if not imdb:
                    stats['sin_imdb'] += 1
                    continue
                path = f'movie/{imdb}' if kind == 'movie' else f'series/{imdb}:{season}:{episode}'
                response = session.get(f'https://peerflix.mov/stream/{path}.json', timeout=(5, 8))
                if response.status_code == 404:
                    stats['sin_ficha'] += 1
                    failures = 0
                    continue
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict) or not isinstance(payload.get('streams'), list):
                    raise ValueError('Respuesta de Peerflix desconocida')
                stats['consultas'] += 1
                failures = 0
                for link in spanish_links(payload['streams']):
                    records.append((*key, *link, 'es-ES', 'Peerflix', day.isoformat()))
            except (requests.RequestException, ValueError) as exc:
                stats['errores'] += 1
                failures += 1
                status = getattr(getattr(exc, 'response', None), 'status_code', None)
                print('Aviso de consulta', key, type(exc).__name__, status, flush=True)
                if status in (403, 429) or failures >= 4:
                    break
        with db:
            stats['enlaces'] = db.executemany(
                'INSERT OR IGNORE INTO torrents_es VALUES (?,?,?,?,?,?,?,?,?,?)', records).rowcount
        if stats['errores']:
            print('::warning::Algunas consultas de torrents quedaron pendientes para la próxima ejecución.')
        print('Torrents en castellano', stats, flush=True)
