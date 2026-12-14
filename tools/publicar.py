"""Reconstruye la base pública y genera un parche acumulativo compatible con Palantir 3.3.11."""
import base64
import datetime as dt
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from catalog import update
from discovery import save_source
import torrents


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'base/catalogo-inicial.sqlite.gz'
PATCH = ROOT / 'moria_3_3_11.up0001'
TABLES = {'pelis':'tmdb','series':'tmdb','enlaces_pelis':'link','enlaces_series':'link'}


def encode(sql):
    b = base64.b64encode(sql.encode('utf-8'))
    n = len(b)//4
    return b[:n][::-1]+b[n:][::-1]


def decode(b):
    n = len(b)//4
    return base64.b64decode(b[:n][::-1]+b[n:][::-1],validate=True).decode('utf-8')


def compress(source,destination):
    with source.open('rb') as inp, destination.open('wb') as out:
        with gzip.GzipFile(filename='',mode='wb',fileobj=out,mtime=0) as compressed:
            shutil.copyfileobj(inp,compressed)


def delta(current, original):
    statements = ['BEGIN TRANSACTION;']
    with closing(sqlite3.connect(current.as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('ATTACH DATABASE ? AS anterior',(original.as_uri()+'?mode=ro',))
        if not db.execute("SELECT 1 FROM anterior.sqlite_master WHERE type='table' AND name='torrents_es'").fetchone():
            statements.append(torrents.SCHEMA + ';')
        tables = {**TABLES, 'torrents_es': 'tipo,tmdb,temporada,episodio,magnet,archivo'}
        for table,key in tables.items():
            columns = [r[1] for r in db.execute('PRAGMA table_info('+table+')')]
            values = ','.join('quote(c."'+col+'")' for col in columns)
            sql = 'SELECT '+values+' FROM main.'+table+' c'
            if db.execute("SELECT 1 FROM anterior.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                match = ' AND '.join('p.'+field+'=c.'+field for field in key.split(','))
                sql += ' WHERE NOT EXISTS (SELECT 1 FROM anterior.'+table+' p WHERE '+match+')'
            sql += ' ORDER BY '+key
            for record in db.execute(sql):
                statements.append('INSERT OR IGNORE INTO '+table+'('+','.join(columns)+') VALUES ('+','.join(record)+');')
    return '\n'.join(statements+['COMMIT;',''])


def build():
    output = ROOT/'dist'
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        original, current = tmp/'inicial.sqlite',tmp/'actual.sqlite'
        with gzip.open(BASE,'rb') as inp, original.open('wb') as out:
            shutil.copyfileobj(inp,out)
        shutil.copyfile(original,current)
        with closing(sqlite3.connect(current)) as db:
            patches = sorted(ROOT.glob('moria_3_3_11.up[0-9][0-9][0-9][0-9]'))
            for patch in patches:
                db.executescript(decode(patch.read_bytes()))
            if db.execute('SELECT count(*) FROM keys').fetchone()[0]:
                raise ValueError('La base pública contiene claves')
        previous = tmp/'anterior.sqlite'
        shutil.copyfile(current,previous)
        profile = tmp/'perfil'
        profile.mkdir()
        cfg = json.loads((ROOT/'fuentes.json').read_text('utf-8'))
        (profile/'carpetas.txt').write_text('\n'.join(cfg['carpetas']),encoding='utf-8')
        for address in cfg['publicaciones']:
            save_source(profile,address)
        if os.environ.get('ALLDEBRID_API_KEY'):
            (profile/'consultar-alldebrid').touch()
        day = dt.date.today()
        results = update(current,profile,day)
        print(json.dumps(results,ensure_ascii=False))
        if results['errores']:
            raise RuntimeError('Fuentes incompletas; se conserva la publicación anterior')
        torrents.collect(current,profile,day)
        additions = delta(current,previous)
        if additions != 'BEGIN TRANSACTION;\nCOMMIT;\n':
            index = int(patches[-1].suffix[3:])+1 if patches else 1
            new_patch = ROOT / ('moria_3_3_11.up%04d' % index)
            with new_patch.open('xb') as patchfile:
                patchfile.write(encode(additions))
            patches.append(new_patch)
        with closing(sqlite3.connect(current)) as db:
            if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('Error de integridad')
        compress(current,output/'catalogo.sqlite.gz')
        signature = hashlib.sha256(BASE.read_bytes())
        for patch in patches:
            signature.update(patch.read_bytes())
        digest = signature.hexdigest()[:16]
        (output/'etiqueta').write_text('catalogo-'+digest,encoding='ascii')


if __name__=='__main__':
    build()
