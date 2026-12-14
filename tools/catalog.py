import datetime as dt
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup
from discovery import collect


MONTHS = 'enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre'.split()
FOLDER = re.compile(r'https://1fichier\.com/dir/[a-zA-Z0-9_-]+/?')
FILE = re.compile(r'https://1fichier\.com/\?[a-z0-9]{5,20}')
EP = re.compile(r'(?<!\w)(?:s(\d{1,2})e(\d{1,3})|(\d{1,2})x(\d{1,3}))(?!\d)', re.I)
ID = re.compile(r'\[tmdbid=(\d+)\]', re.I)
TABLES = {'tv': ('series', 'enlaces_series'), 'movie': ('pelis', 'enlaces_pelis')}


def fetch(url, params=None):
    response = requests.get(url, params=params, timeout=(5, 15))
    response.raise_for_status()
    return response


def listings(kind, day):
    paths = ['movie/now-playing'] if kind == 'movie' else ['tv/airing-today', 'tv/on-the-air']
    found = {}
    for path in paths:
        for page in (1, 2):
            html = fetch('https://www.themoviedb.org/' + path, {'language': 'es-ES', 'page': page}).content
            soup = BeautifulSoup(html, 'html.parser')
            cards = soup.select('a[data-media-type="' + kind + '"][href] h2')
            if not cards:
                raise ValueError('TMDB no ha devuelto fichas de ' + kind)
            for heading in cards:
                a = heading.parent
                match = re.match('/' + kind + r'/(\d+)(?:[-/?]|$)', a['href'])
                date_label = a.find_next_sibling(class_='release_date')
                if not match or not date_label:
                    continue
                parts = date_label.get_text(strip=True).lower().split(' de ')
                if len(parts) != 3 or parts[1] not in MONTHS:
                    continue
                released = dt.date(int(parts[2]), MONTHS.index(parts[1])+1, int(parts[0]))
                if not day - dt.timedelta(days=90) <= released <= day:
                    continue
                tmdb = int(match[1])
                title = heading.get_text(strip=True)
                found[tmdb] = (kind, tmdb, 0, 0, title, released.isoformat(),
                               'https://www.themoviedb.org/' + kind + '/' + str(tmdb))
    return list(found.values())


def schedule(db, date, path, country):
    params = {'date': date}
    if country:
        params['country'] = country
    result = []
    for ep in fetch('https://api.tvmaze.com/' + path, params).json():
        show = ep.get('show') or ep.get('_embedded', {}).get('show', {})
        if show.get('type') != 'Scripted' or not ep.get('number') or not ep.get('season'):
            continue
        rows = db.execute('SELECT tmdb,titulo FROM series WHERE titulo=? COLLATE NOCASE AND fecha=?',
                          (show.get('name'), show.get('premiered'))).fetchall()
        if len(rows) == 1:
            tmdb, title = rows[0]
            result.append(('tv', tmdb, ep['season'], ep['number'], title, date, ep['url']))
    return result


def present(db, kind, tmdb, season=0, episode=0):
    table = TABLES[kind][1]
    query = 'SELECT 1 FROM ' + table + ' WHERE tmdb=?'
    args = [tmdb]
    if season:
        query += ' AND temporada=? AND episodio=?'
        args += [season, episode]
    return bool(db.execute(query + ' LIMIT 1', args).fetchone())


def folder_items(folder):
    if not FOLDER.fullmatch(folder):
        raise ValueError('La fuente debe ser una carpeta compartida de 1fichier')
    items = fetch(folder, {'json': 1}).json()
    if not isinstance(items, list):
        raise ValueError('La carpeta no ha devuelto una lista de archivos')
    return items


def import_files(db, rows, record=None):
    added = 0
    for row in rows:
        name, url = row.get('filename', ''), row.get('link', '')
        tag, ep = ID.search(name), EP.search(name)
        if not FILE.fullmatch(url) or not re.search(r'\.(mkv|mp4|avi|m4v)$', name, re.I):
            continue
        kind = 'tv' if ep else 'movie'
        season, number = (int(ep[1] or ep[3]), int(ep[2] or ep[4])) if ep else (0, 0)
        if kind == 'tv' and (not season or not number):
            continue
        table, links = TABLES[kind]
        if tag:
            tmdb = int(tag[1])
        else:
            prefix = name[:ep.start()] if ep else name
            year = re.search(r'(?<!\d)(?:19|20)\d{2}(?!\d)',prefix)
            if not ep and not year:
                continue
            plain = prefix[:year.start()] if year else prefix
            plain = re.sub(r'[._]+',' ',plain).strip(' -[(')
            sql = 'SELECT tmdb FROM '+table+' WHERE titulo=? COLLATE NOCASE'
            params = [plain]
            if year:
                sql += ' AND substr(fecha,1,4)=?'
                params.append(year[0])
            matches = db.execute(sql,params).fetchall()
            if len(matches) != 1:
                continue
            tmdb = matches[0][0]
        title = db.execute('SELECT titulo FROM ' + table + ' WHERE tmdb=?', (tmdb,)).fetchone()
        if not title:
            continue
        # Movie and TV identifiers have separate namespaces. Verify the movie title as well.
        normalize = lambda s: ' '.join(re.findall(r'\w+', s.casefold()))
        if kind == 'movie' and tag and not (' ' + normalize(title[0]) + ' ') in (' ' + normalize(name[:tag.start()]) + ' '):
            continue
        if record:
            record(kind,tmdb,season,number,url,name,row.get('source',''))
        if present(db, kind, tmdb, season, number):
            continue
        if any(db.execute('SELECT 1 FROM ' + pair[1] + ' WHERE link=?',(url,)).fetchone() for pair in TABLES.values()):
            continue
        quality = re.search(r'\b(2160p|1080p|720p|4K|DV)\b', name, re.I)
        tracks = re.search(r'\[((?:spa|esp|eng)(?:\s*[,/]\s*(?:spa|esp|eng))*)\]', name, re.I)
        audio = ','.join(re.findall('esp|eng', tracks[1].lower().replace('spa','esp'))) if tracks else ''
        cols = ['link','tmdb','calidad','audio','info']
        values = [url,tmdb,quality[0] if quality else '',audio,'']
        if ep:
            cols += ['temporada','episodio']
            values += [season,number]
        db.execute('INSERT INTO ' + links + '(' + ','.join(cols) + ') VALUES (' + ','.join('?' for _ in cols) + ')', values)
        added += 1
    return added


def update(catalog, data, day=None):
    day = day or dt.date.today()
    data.mkdir(parents=True, exist_ok=True)
    if not catalog.is_file():
        raise RuntimeError('No se encuentra la base local de Palantir')
    errors = []
    def attempt(label, func):
        try:
            return func()
        except (ValueError, KeyError, requests.RequestException) as exc:
            errors.append(label + ': ' + type(exc).__name__)
            return []

    with closing(sqlite3.connect(catalog.as_uri()+'?mode=rw', uri=True, timeout=15)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('ATTACH DATABASE ? AS novedades', (str(data/'novedades.sqlite'),))
        db.execute('CREATE TABLE IF NOT EXISTS novedades.fichas (tipo TEXT,tmdb INTEGER,temporada INTEGER,episodio INTEGER,titulo TEXT,fecha TEXT,fuente TEXT,PRIMARY KEY(tipo,tmdb,temporada,episodio))')
        db.execute('CREATE TABLE IF NOT EXISTS novedades.controles (clave TEXT PRIMARY KEY, valor TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS novedades.asociaciones (tipo TEXT,tmdb INTEGER,temporada INTEGER,episodio INTEGER,url TEXT,nombre TEXT,fuente TEXT,PRIMARY KEY(tipo,tmdb,temporada,episodio,url))')
        candidates = []
        for kind in TABLES:
            candidates.extend(attempt('TMDB '+kind, lambda: listings(kind,day)))
        # Backfill a missed day on the next pass, bounded to one week per source.
        markers = {}
        for path,country in [('schedule','ES'),('schedule','US'),('schedule/web','')]:
            key = path+country
            row = db.execute('SELECT valor FROM novedades.controles WHERE clave=?',(key,)).fetchone()
            start = max(day-dt.timedelta(days=7),dt.date.fromisoformat(row[0])) if row else day-dt.timedelta(days=7)
            for i in range((day-start).days+1):
                date = (start+dt.timedelta(days=i)).isoformat()
                before = len(errors)
                candidates.extend(attempt('TVmaze '+key+' '+date,lambda: schedule(db,date,path,country)))
                if len(errors)>before:
                    break
                markers[key] = date
        folders = (data/'carpetas.txt')
        sources = folders.read_text(encoding='utf-8-sig').splitlines() if folders.exists() else []
        files = collect(data, errors)
        for folder in dict.fromkeys(f.strip() for f in sources if f.strip() and not f.lstrip().startswith('#')):
            for entry in attempt('1fichier',lambda: folder_items(folder)):
                files.append(dict(entry,source=folder))
        backup = data/'catalogo-antes-de-actualizar.sqlite'
        if (candidates or files) and not backup.exists():
            tmp = backup.with_suffix('.'+str(os.getpid())+'.tmp')
            with closing(sqlite3.connect(tmp)) as copy:
                db.backup(copy)
            os.replace(tmp,backup)
        new_titles = {'tv':0,'movie':0}
        with db:
            db.execute('BEGIN IMMEDIATE')
            for kind,tmdb,season,episode,title,date,source in candidates:
                if not season:
                    table = TABLES[kind][0]
                    existed = db.execute('SELECT 1 FROM '+table+' WHERE tmdb=?',(tmdb,)).fetchone()
                    cur = db.execute('INSERT OR IGNORE INTO '+table+'(tmdb,titulo,fecha,plot,poster,fondo,genero,mpaa,trailer,clearlogo,rating) VALUES (?,?,?,\'\',\'\',\'\',\'\',\'\',\'\',\'\',\'\')',(tmdb,title,date))
                    new_titles[kind] += cur.rowcount
                    if existed and present(db,kind,tmdb):
                        continue
                elif present(db,kind,tmdb,season,episode):
                    continue
                db.execute('INSERT OR REPLACE INTO novedades.fichas VALUES (?,?,?,?,?,?,?)',(kind,tmdb,season,episode,title,date,source))
            def record(*values):
                db.execute('INSERT OR REPLACE INTO novedades.asociaciones VALUES (?,?,?,?,?,?,?)',values)
            added = import_files(db,files,record)
            for key, value in markers.items():
                db.execute('INSERT OR REPLACE INTO novedades.controles VALUES (?,?)',(key,value))
            summary = dict(peliculas=new_titles['movie'],series=new_titles['tv'],enlaces=added,errores=errors)
            db.execute('INSERT OR REPLACE INTO novedades.controles VALUES (?,?)',('resultado',json.dumps(summary,ensure_ascii=False)))
            if not errors:
                db.execute('INSERT OR REPLACE INTO novedades.controles VALUES (?,?)',('ultima',str(int(time.time()))))
        return summary
