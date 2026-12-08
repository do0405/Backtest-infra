"""Bounded, authenticated overflow storage for Extra's portable checkpoint."""
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory, TemporaryFile

from backtest_data.remote.codec import loads, pack
from backtest_data.remote.encrypted import HEADER, decrypt_file, encrypt_file
from backtest_data.remote.releases import MAX_STATE, read_state, write_state


FORMAT = 'backtest_extra_checkpoint_parts_v1'
INLINE_LIMIT = MAX_STATE
PART_LIMIT = 32 * 1024**2
MAX_EXPANDED = 512 * 1024**2
MAX_PARTS = 32
_JSON = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _name(index):
    return f'extra-checkpoint-{index:03d}.json.gz.enc'


def _write_wire(stream, state):
    if not isinstance(state, dict) or len(state)>512 or any(type(k) is not str or len(k)>256 for k in state):
        raise ValueError('bounded Extra checkpoint fields required')
    fields = []
    stream.write(b'{')
    for key in sorted(state):
        prefix = (',' if fields else '') + _JSON.encode(key) + ':'
        stream.write(prefix.encode('utf-8'))
        start = stream.tell()
        for token in _JSON.iterencode(pack({key:state[key]})[key]):
            stream.write(token.encode('utf-8'))
            if stream.tell()>=MAX_EXPANDED:
                raise ValueError('Extra checkpoint expansion budget exceeded')
        fields.append([key,stream.tell()-start])
    stream.write(b'}')
    return fields,stream.tell()


def _read_wire(stream, fields):
    state = {}
    if stream.read(1)!=b'{':
        raise ValueError('invalid Extra checkpoint payload header')
    for key,size in fields:
        member = (_JSON.encode(key)+':').encode('utf-8')
        prefix = (b',' if state else b'')+member
        if stream.read(len(prefix))!=prefix:
            raise ValueError('invalid Extra checkpoint field framing')
        state.update(loads(b'{'+member+stream.read(size)+b'}'))
    if stream.read(2)!=b'}':
        raise ValueError('invalid Extra checkpoint payload footer')
    return state


def write_checkpoint(path, state, *, key, binding):
    """Keep the legacy gzip for small states. Keep large complete state in encrypted parts."""
    path = Path(path)
    parts = []
    assets = []
    with TemporaryFile(dir=path.parent) as stream:
        fields,size = _write_wire(stream,state)
        stream.seek(0)
        if size<=INLINE_LIMIT:
            with path.open('xb') as file,gzip.GzipFile(fileobj=file,mode='wb',mtime=0,filename='') as output:
                shutil.copyfileobj(stream,output)
            return assets
        if len(range(0,size,PART_LIMIT))>MAX_PARTS:
            raise ValueError('Extra checkpoint part count exceeded')
        digest = sha256()
        with TemporaryDirectory(prefix='extra-checkpoint-',dir=path.parent) as scratch:
            for index in range(len(range(0,size,PART_LIMIT))):
                payload = stream.read(PART_LIMIT)
                digest.update(payload)
                asset = path.parent/_name(index)
                compressed = Path(scratch)/f'{index}.gz'
                compressed.write_bytes(gzip.compress(payload,mtime=0))
                record = encrypt_file(compressed,asset,key=key,binding=f'{binding}:{asset.name}')
                parts.append({'expanded_bytes':len(payload),'record':record})
                assets.append(asset)
        write_state(path,{'format':FORMAT,'expanded_bytes':size,'sha256':digest.hexdigest(),
                          'fields':fields,'parts':parts})
    print(json.dumps({'status':'extra_checkpoint_parts_ready','expanded_bytes':size,'parts':len(parts)}),flush=True)
    return assets


def _validate_descriptor(value):
    if set(value)!={'format','expanded_bytes','sha256','fields','parts'}:
        raise ValueError('invalid Extra checkpoint descriptor')
    size,parts,fields = (value[k] for k in ('expanded_bytes','parts','fields'))
    if (type(size) is not int or not 0<size<=MAX_EXPANDED or not isinstance(value['sha256'],str)
        or not re.fullmatch('[0-9a-f]{64}',value['sha256'])
        or not isinstance(parts,list) or not 1<=len(parts)<=MAX_PARTS
        or not isinstance(fields,list) or not 1<=len(fields)<=512):
        raise ValueError('invalid Extra checkpoint bounds')
    total = 0
    for part in parts:
        if not isinstance(part,dict) or set(part)!={'expanded_bytes','record'}:
            raise ValueError('invalid Extra checkpoint part')
        expanded,record = part['expanded_bytes'],part['record']
        if (type(expanded) is not int or not 0<expanded<=PART_LIMIT or not isinstance(record,dict)
            or set(record)!={'bytes','sha256'} or type(record['bytes']) is not int
            or not HEADER.size+16<record['bytes']<=PART_LIMIT+1048576
            or not isinstance(record['sha256'],str)
            or not re.fullmatch('[0-9a-f]{64}',record['sha256'])):
            raise ValueError('invalid Extra checkpoint part bounds')
        total += expanded
    names = []
    field_bytes = 2+len(fields)-1
    for entry in fields:
        if not isinstance(entry,list) or len(entry)!=2:
            raise ValueError('invalid Extra checkpoint field')
        name,count = entry
        if not isinstance(name,str) or len(name)>256 or type(count) is not int or not 0<count<=size:
            raise ValueError('invalid Extra checkpoint field bounds')
        names.append(name)
        field_bytes += len((_JSON.encode(name)+':').encode('utf-8'))+count
    if total!=size or field_bytes!=size or names!=sorted(set(names)):
        raise ValueError('inconsistent Extra checkpoint framing')


def read_checkpoint(path, *, key, binding, fetch):
    path = Path(path)
    value = read_state(path)
    if value.get('format')!=FORMAT:
        return value
    _validate_descriptor(value)
    digest = sha256()
    with TemporaryFile(dir=path.parent) as stream, TemporaryDirectory(prefix='extra-restore-',dir=path.parent) as scratch:
        for index,part in enumerate(value['parts']):
            name = _name(index)
            encrypted = fetch(name,part['record']['bytes'])
            compressed = Path(scratch)/f'{index}.gz'
            decrypt_file(encrypted,compressed,key=key,binding=f'{binding}:{name}',record=part['record'])
            with gzip.open(compressed,'rb') as source:
                payload = source.read(part['expanded_bytes']+1)
            if len(payload)!=part['expanded_bytes']:
                raise ValueError('Extra checkpoint part expansion mismatch')
            digest.update(payload)
            stream.write(payload)
        if digest.hexdigest()!=value['sha256']:
            raise ValueError('Extra checkpoint payload digest mismatch')
        stream.seek(0)
        return _read_wire(stream,value['fields'])
