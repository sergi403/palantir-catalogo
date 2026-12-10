import html
import re
import sqlite3
import time
from contextlib import closing
from urllib.parse import urlencode, urlsplit

import requests
from bs4 import BeautifulSoup


DIRECT = re.compile(r'https?://(?:www\.)?1fichier\.com/\?([a-z0-9]{5,20})(?=$|[\s\x22\x27<>&#)\],.;])', re.I)


def search_url(title, date, season=0, episode=0, series=False):
    term = '"{}"'.format(title.replace('"', ' '))
    if season:
        term += ' ("S{:02}E{:02}" OR "{}x{:02}" OR "{:02}x{:02}" OR "T{}")'.format(
            season, episode, season, episode, season, episode, season)
    elif date:
        term += ' ' + date[:4] + (' serie' if series else ' película')
    return 'https://www.google.com/search?' + urlencode({'q': term + ' "1fichier"'})


def connect(data):
    data.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(str(data/'fuentes.sqlite'), timeout=15)
    db.execute('CREATE TABLE IF NOT EXISTS paginas (url TEXT PRIMARY KEY)')
    db.execute('CREATE TABLE IF NOT EXISTS archivos (url TEXT PRIMARY KEY, nombre TEXT, revisar INTEGER DEFAULT 0)')
    db.execute('CREATE TABLE IF NOT EXISTS origenes (url TEXT, fuente TEXT, visto INTEGER NOT NULL, PRIMARY KEY(url,fuente))')
    db.execute('CREATE TABLE IF NOT EXISTS consultas (url TEXT PRIMARY KEY, estado TEXT, fecha INTEGER)')
    return db


def remember(db, links, source):
    now = int(time.time())
    with db:
        db.executemany('INSERT OR IGNORE INTO archivos(url) VALUES (?)', [(url,) for url in links])
        db.executemany('INSERT OR IGNORE INTO origenes VALUES (?,?,?)',
                       [(url,source,now) for url in links])


def links_in(text):
    return sorted({'https://1fichier.com/?' + m[1].lower() for m in DIRECT.finditer(html.unescape(text))})


def parse_page(text):
    soup = BeautifulSoup(text, 'html.parser')
    for tag in soup(['script','style']):
        tag.decompose()
    parts = [soup.get_text(' ', strip=True)]
    for node in soup.find_all(True):
        for field in ('href','url'):
            if node.has_attr(field):
                parts.append(str(node[field]))
    return links_in('\n'.join(parts))


def save_source(data, address):
    address = address.strip()
    parsed = urlsplit(address)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Introduce la dirección HTTPS de la publicación o del archivo.')
    with closing(connect(data)) as db, db:
        if parsed.hostname.lower() in ('1fichier.com','www.1fichier.com'):
            links = links_in(address)
            if len(links) != 1 or not re.fullmatch(r'[a-z0-9]{5,20}(?:[&#].*)?',parsed.query,re.I) or parsed.path != '/':
                raise ValueError('Se necesita un enlace de archivo: https://1fichier.com/?identificador')
            remember(db,links,'Enlace añadido manualmente')
        else:
            db.execute('INSERT OR IGNORE INTO paginas VALUES (?)',(address,))


def page_links(url):
    with requests.get(url, timeout=(5,15), stream=True) as response:
        response.raise_for_status()
        buf = bytearray()
        for chunk in response.iter_content(65536):
            buf.extend(chunk)
            if len(buf)>4*1024*1024:
                raise ValueError('La publicación supera 4 MiB')
        return parse_page(buf.decode(response.encoding or 'utf-8',errors='replace'))


def consult(links, key, db=None):
    response = requests.post('https://api.alldebrid.com/v4/link/infos',
                             headers={'Authorization':'Bearer '+key},
                             data=[('link[]',url) for url in links],
                             timeout=(5,20), allow_redirects=False)
    response.raise_for_status()
    result = response.json()
    if result.get('status') != 'success':
        raise ValueError('AllDebrid: '+str(result.get('error',{}).get('code','sin respuesta')))
    if db is not None:
        with db:
            db.executemany('INSERT OR REPLACE INTO consultas VALUES (?,?,?)',
                           [(entry['link'], (entry.get('error') or {}).get('code') or
                             ('OK' if entry.get('filename') else 'SIN_NOMBRE'),int(time.time()))
                            for entry in result['data']['infos'] if entry.get('link') in links])
    return {entry['link']:entry['filename'] for entry in result['data']['infos']
            if entry.get('link') in links and entry.get('filename') and not entry.get('error')}


def collect(data, errors):
    if not (data/'fuentes.sqlite').is_file():
        return []
    with closing(connect(data)) as db:
        for i,(source,) in enumerate(db.execute('SELECT url FROM paginas').fetchall(),1):
            try:
                links = page_links(source)
                remember(db,links,source)
            except (requests.RequestException,ValueError) as exc:
                errors.append('Publicación {}: {}'.format(i,type(exc).__name__))
        now = int(time.time())
        pending = [row[0] for row in db.execute(
            'SELECT url FROM archivos WHERE nombre IS NULL AND revisar<=? ORDER BY revisar,rowid LIMIT 100',(now,))]
        if pending and (data/'consultar-alldebrid').exists():
            import os
            key = os.environ.get('ALLDEBRID_API_KEY')
            if not key:
                errors.append('AllDebrid: falta vincular la cuenta en Palantir')
            else:
                for start in range(0,len(pending),10):
                    group = pending[start:start+10]
                    try:
                        names = consult(group,key,db)
                    except (requests.RequestException,ValueError,KeyError) as exc:
                        errors.append('Consulta AllDebrid: '+type(exc).__name__)
                        break
                    with db:
                        db.executemany('UPDATE archivos SET nombre=?, revisar=? WHERE url=?',
                                       [(names.get(u),now+86400,u) for u in group])
        return [{'filename':name,'link':url} for name,url in db.execute(
            'SELECT nombre,url FROM archivos WHERE nombre IS NOT NULL')]
