"""Atomic, selected-save recruitment and guarded identity editing.

Creation uses an explicit version-36 record, never another character's state.
These edits are data-derived candidates until their game checks are reported.
"""
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import struct

import fefw_core as core
import facilities
import story

HERE = Path(__file__).resolve().parent
MIN_NUMBER, MAX_NUMBER = 1, 254  # 0 and 255 are not allocated.


@lru_cache(maxsize=1)
def catalog():
    try:
        raw = json.loads((HERE/'unit_catalog.json').read_text(encoding='utf8'))
        if raw['schema'] != 1: raise ValueError('unknown schema')
        entries = {int(k,16):v for k,v in raw['entries'].items()}
        aliases = {}
        for h,r in entries.items():
            if core.id_hash(r['pid']) != h or not r['name'] or r['level'] != 1:
                raise ValueError('invalid identity/defaults')
            if not 1 <= r['hp'] <= 999 or len(r['skills']) != 6:
                raise ValueError('invalid unit defaults')
            classes = r.get('registered_classes', [r['class']])
            if (not 1 <= len(classes) <= 255 or len(set(classes)) != len(classes)
                    or r['class'] not in classes or any(not 0 < int(c,16) <= 0xffffffff for c in classes)):
                raise ValueError('invalid registered classes')
            for a in [h, *(int(a,16) for a in r['aliases'])]:
                if a in aliases and aliases[a] != h: raise ValueError('ambiguous character alias')
                aliases[a] = h
        return entries
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise core.SaveError(f'无法读取可添加单位的目录：{exc}') from exc


@lru_cache(maxsize=1)
def identities():
    return {a:h for h,r in catalog().items() for a in [h,*(int(x,16) for x in r['aliases'])]}


def canonical(person):
    return identities().get(person, person)


def apply_labels(names):
    """Label recovered primary flags and distinguish existing alternate keys."""
    updates = {}
    try:
        legacy = json.loads((HERE/'unit_ids.json').read_text(encoding='utf8'))
    except (OSError, ValueError) as exc:
        raise core.SaveError(f'Cannot load unit labels: {exc}') from exc
    known_names = {row['name'] for row in catalog().values()}
    # Older catalogue keys based on English names are not recovered Person
    # aliases. Mark their existing labels as unverified; never merge identities
    # or synthesize new save flags from these names.
    for meta in legacy.values():
        if meta.get('src') != 'key' or meta.get('name') not in known_names:
            continue
        pid = meta.get('pid', '')
        if not pid.startswith('PID_'):
            continue
        for token, prefix in (('加入_', 'Recruited'), ('面識_', 'Met')):
            key = token + pid[4:];h = core.id_hash(key)
            if names.get(h, {}).get('name') == key:
                updates[h] = {**names[h], 'label': f"{prefix}: {meta['name']} (unverified alias)"}
    for row in catalog().values():
        for key, prefix in ((row['recruit_flag'], 'Recruited'), (row['met_flag'], 'Met')):
            if not key:
                continue
            h = core.id_hash(key)
            if names.get(h, {}).get('name', key) != key:
                raise core.SaveError(f'Conflicting unit flag identity for {h:08x}')
            updates[h] = {**names.get(h, {}), 'name': key, 'label': f"{prefix}: {row['name']}"}
    for h, meta in names.items():
        key = meta.get('name', '')
        for token, prefix in (('加入_', 'Recruited'), ('面識_', 'Met')):
            if not key.startswith(token):
                continue
            person = core.id_hash('PID_' + key[len(token):])
            main = identities().get(person)
            if main is None or main == person:
                continue
            if core.id_hash(key) != h:
                raise core.SaveError(f'Conflicting alternate unit flag identity for {h:08x}')
            updates[h] = {**meta, 'label': f"{prefix}: {catalog()[main]['name']} (alternate record)"}
    names.update(updates)


def require_context(f):
    info = story.read(f)
    if not ((info.part in (1, 2) and info.route in (1, 2, 3, 4))
            or (info.part == 3 and info.route == 9)):
        raise core.SaveError('添加单位或修改编号支持四位主角的第1、2部，以及伊修玛尔的第3部救世篇。')
    kind=context(f, info)
    if kind == 'mid-battle':
        raise core.SaveError('测试中，战斗期间添加的后备单位未在游戏内出现。请使用出击准备、自由行动或章节开始存档添加或恢复单位。')
    if kind == 'world-map':
        raise core.SaveError('世界地图战斗状态下无法添加单位。请使用常规出击准备、自由行动或章节开始存档。')
    if kind not in ('free-time', 'pre-battle', 'chapter-start'):
        raise core.SaveError('当前存档状态不支持添加单位。')
    if f.block('UnitPool') is None: raise core.SaveError('找不到当前单位记录区。')
    # Also validates the supported live flag store before touching any record.
    recruitment_map(f)
    return info


def context(f, info=None):
    info = info or story.read(f)
    mode=bytes(f.payload[info.header+20:info.header+22])
    if mode == b'\x12\x02':
        # The preparation flag distinguishes tactical setup from an active fight.
        # World-map battle mode has a different lifecycle and is not inferred here.
        return {1:'pre-battle',0:'mid-battle'}.get(f.payload[info.header+17], 'unsupported')
    return {b'\x12\x05':'free-time', b'\x12\x04':'world-map',
            b'\x10\x0b':'chapter-start'}.get(mode, 'unsupported')


def recruitment_map(f):
    # Native chapter checkpoints can precede the facility-map anchors.
    return facilities.locate_member(f, facilities.GENERAL_MEMBER)


def _unit_gear(f, u):
    """Read equipment and number forwards, including the v9 battle object.

    Battle-only history can have another version; tail-marker searches are not
    suitable for identifying its number. No battle state is written here.
    """
    p=f.payload; cur=f.ptr(u.start+72)
    if cur < u.start+76 or cur+8>u.end:
        raise core.SaveError('无法识别单位的技能字段结构。')
    cur+=8
    for _ in range(7):
        nxt=f.ptr(cur)
        if not cur+4<=nxt<=u.end: raise core.SaveError('无法识别单位的战技或特技列表结构。')
        cur=nxt
    if cur+3>=u.end or p[cur]!=35: raise core.SaveError('无法识别单位的装备记录版本。')
    ride_at=cur+1
    if p[ride_at]==0: ride=None;cur=ride_at+1
    else:
        ride,cur=core.Ride.read(p,ride_at,u.end)
        if ride is None: raise core.SaveError('无法识别单位的坐骑记录。')
    legion_at=cur;legion=None
    if p[cur]==0:cur+=1
    elif p[cur]==1 and cur+17<u.end:
        legion=core.Legion(p[cur+1],p[cur+2],struct.unpack_from('<Q',p,cur+9)[0]);cur+=17
    else:raise core.SaveError('无法识别单位的军团兵记录。')
    if p[u.start+5]==1:
        at=(cur+3)&~3
        if any(p[cur:at]) or at+5>=u.end:raise core.SaveError('无法识别战斗状态的数据对齐方式。')
        end=f.ptr(at)
        if not at+5<end<u.end-12 or p[at+4]!=9:
            raise core.SaveError('无法识别单位的战斗状态记录。')
        number_at=end+1
    else:
        number_at=cur+1
    if (number_at+10>=u.end or p[number_at-1]!=0 or p[number_at+1]!=0
            or p[number_at+2] not in (2,3)
            or p[number_at+9] not in (33,65)):
        raise core.SaveError('无法识别单位的身份字段结构。')
    return core.Gear(p[number_at],ride_at,legion_at-ride_at,ride,
                     legion_at,cur-legion_at,legion)


def unit_gear(f, u):
    """Read equipment and number forwards, returning None if the layout is unrecognized."""
    try:
        return _unit_gear(f, u)
    except (core.SaveError, IndexError, struct.error):
        return None


def _pool_groups(f, *, with_gear: bool = True):
    """Decode counted player, reserve and opponent lists without merging them."""
    pool=f.block('UnitPool')
    if pool is None or f.payload[pool.start+4]!=0:
        raise core.SaveError('无法识别当前单位记录区。')
    tree=f.tree();at=pool.start+5;groups=[];seen=set()
    while at<pool.end:
        kind=f.payload[at]
        if kind==255:
            if bytes(f.payload[at:pool.end])!=b'\xff'+bytes(pool.end-at-1) or pool.end-at>4:
                raise core.SaveError('当前单位记录区后有未知数据。')
            return groups
        if kind not in (0,1,3,4,5,6,7) or kind in seen or at+3>pool.end:
            raise core.SaveError('当前单位记录区中有未知或重复的分组。')
        seen.add(kind);count=f.u16(at+1);start=(at+6)&~3
        if any(f.payload[at+3:start]):raise core.SaveError('当前单位记录区的填充数据未知。')
        cursor=start;rows=[]
        for _ in range(count):
            if cursor+84>pool.end:raise core.SaveError('当前单位记录区不完整。')
            end=f.ptr(cursor)
            if (not cursor+84<=end<=pool.end or end%4 or tree.node_at(cursor)<0
                    or f.payload[cursor+4]!=36 or f.payload[cursor+5] not in (0,1)):
                raise core.SaveError('存在无法识别或不完整的单位记录。')
            u=core.SaveUnit.read(f,cursor)
            rows.append((u,_unit_gear(f,u) if with_gear else None))
            cursor=end
        groups.append((kind,at,cursor,rows));at=cursor
    raise core.SaveError('找不到当前单位记录区的结束标记。')


def pool_groups(f, *, with_gear: bool = True):
    try:
        return _pool_groups(f, with_gear=with_gear)
    except (IndexError, struct.error) as exc:
        raise core.SaveError('单位记录不完整或格式异常，已拒绝修改。') from exc


def roster(f):
    """All player records, including reserves and story-hidden units.

    Opponents may legitimately share an identity (including a protagonist).
    Their numbers are reserved separately during allocation.
    """
    return [row for kind,_,_,rows in pool_groups(f) if kind in (0,4,5,6,7) for row in rows]


def roster_units(f):
    """All player SaveUnit records across UnitPool groups without requiring gear parsing."""
    return [u for kind,_,_,rows in pool_groups(f, with_gear=False)
            if kind in (0,4,6,7) for u,_ in rows]


def flag_values(f):
    return {x.hash:x.value for x in recruitment_map(f).flags}


def status(f, person, rows=None, values=None):
    row = catalog()[person]
    hits = [(u,g) for u,g in (roster(f) if rows is None else rows) if canonical(u.person)==person]
    if hits:
        if len(hits)>1: return 'Duplicate character records — review required'
        if hits[0][0].person != person: return 'Alternate record exists — review required'
        if len(withdrawn(f, person)) == len(hits):
            return 'Withdrawn — use Restore withdrawn unit'
        recruited = (flag_values(f) if values is None else values).get(core.id_hash(row['recruit_flag']))
        if recruited == 1: return 'Already in party'
        if recruited in (None,0) and hits[0][0].flags == 0:
            return 'Existing inactive record — restore recruitment'
        return 'Existing record — recruitment state needs review'
    return row['restriction'] or 'Not present — add level 1'


def status_label(state):
    labels = {
        'Duplicate character records — review required': '有重复的单位记录，需核对',
        'Alternate record exists — review required': '已有变体记录，需核对',
        'Withdrawn — use Restore withdrawn unit': '已阵亡退场 —— 请使用「恢复退场单位」',
        'Already in party': '已在队伍中',
        'Existing inactive record — restore recruitment': '已有未加入记录，可恢复加入状态',
        'Existing record — recruitment state needs review': '已有单位记录，需核对加入状态',
        'Not present — add level 1': '可添加为 LV 1 单位',
    }
    return labels.get(state, state)


def _equipment_records(f):
    """Typed reference fields only: no raw-byte search/replace."""
    result=[]; seen=set()
    party=core.party_store(f)
    if party is None:
        raise core.SaveError('无法识别队伍装备资源池。')
    for st in (party, core.reliquary_store(f)):
        if not st: continue
        for kind,at in (('ride',st[1]),('legion',st[2])):
            if at in seen: continue
            seen.add(at)
            end=f.ptr(at)
            if end<at+7 or end>len(f.payload) or f.payload[at+4]!=0:
                raise core.SaveError('装备资源池的头部结构未知。')
            count=f.u16(at+5); pos=at+7
            for _ in range(count):
                if pos >= end: raise core.SaveError('装备资源池数据不完整。')
                if f.payload[pos] == 0: pos+=1;continue
                if kind=='ride':
                    obj,nxt=core.Ride.read(f.payload,pos,end)
                    if obj is None: raise core.SaveError('无法识别坐骑记录。')
                    result.append((pos+9,obj.owner,obj.allies));pos=nxt
                else:
                    if f.payload[pos]!=1 or pos+17>end: raise core.SaveError('无法识别军团兵记录。')
                    result.append((pos+2,f.payload[pos+2],b''));pos+=17
            if end-pos>3 or any(f.payload[pos:end]):
                raise core.SaveError('装备资源池末尾有未知数据。')
    return result


def _references(f, rows):
    refs = _equipment_records(f)
    for u,g in rows:
        if g.ride: refs.append((g.ride_at+9,g.ride.owner,g.ride.allies))
        if g.legion: refs.append((g.legion_at+2,g.legion.owner,b''))
    return refs


def next_number(f):
    rows=roster(f)
    people=[canonical(u.person) for u,_ in rows]
    if len(people)!=len(set(people)): raise core.SaveError('请先核对现有的重复单位记录。')
    all_rows=[row for _,_,_,group in pool_groups(f) for row in group]
    nums=[g.unit_number for _,g in all_rows]
    if len(nums)!=len(set(nums)): raise core.SaveError('请先修复重复的单位编号。')
    refs=_references(f,all_rows)
    if any(allies for _,_,allies in refs):
        raise core.SaveError('存档中的坐骑友好度引用尚未确认，无法分配新单位编号。')
    used=set(nums)|{owner for _,owner,_ in refs if owner not in (0,255)}
    # Do not recycle holes: other records may retain a historical identity.
    number=max(used,default=0)+1
    if not MIN_NUMBER<=number<=MAX_NUMBER: raise core.SaveError('没有可用的空闲单位编号。')
    return number


def _recruit(f,row):
    work=f.copy()
    for name in (row['recruit_flag'],row['met_flag']):
        if not name: continue
        fm=recruitment_map(work);h=core.id_hash(name)
        matches=[x for x in fm.flags if x.hash==h]
        if len(matches)>1 or (matches and (matches[0].wide or matches[0].value not in (0,1))):
            raise core.SaveError('加入或会面状态未知，已拒绝修改。')
        if matches:
            work.payload[matches[0].offset]=1
        else:
            work=core.SaveFile(core.flag_add(work,fm,h,1))
    return work


def _record(row,number,at):
    """Construct the observed record format from typed fields and empty history."""
    b=bytearray(72);b[4]=36
    struct.pack_into('<II',b,10,core.id_hash(row['pid']),int(row['class'],16))
    # Independent positive 31-bit seed words, within the observed native range.
    # Their initialization is inferred and still needs game level-up checks.
    seed=hashlib.sha256(f"{row['pid']}:{number}".encode()).digest()[:8]
    struct.pack_into('<II',b,18,*(max(1,x & 0x7fffffff) for x in struct.unpack('<II',seed)))
    b[59]=1;struct.pack_into('<H',b,64,row['hp'])
    def leaf(body):
        start=len(b);b.extend(bytes(4)+body);b.extend(bytes(-len(b)%4))
        struct.pack_into('<I',b,start,at+len(b)+32)
    mastery=bytes([len(row['masteries'])])+b''.join(struct.pack('<BH',i,v) for i,v in row['masteries'])
    classes = row.get('registered_classes', [row['class']])
    leaf(mastery+bytes([len(classes)])+b''.join(struct.pack('<IBB',int(c,16),0,4) for c in classes))
    b.extend(b'\xff\xff\xff\xff\0\0\0\0')
    inventory=row['items']+row['magic']
    leaf(bytes([0,len(row['items']),len(row['magic'])])+b''.join(b'\x41'+struct.pack('<I',int(h,16)) for h in inventory))
    for skills in row['skills']:
        leaf(b'\0'+struct.pack('<H',len(skills))+b''.join(b'\x43'+struct.pack('<I',int(h,16)) for h in skills))
    # Version 35 equipment, no mount/battalion, number, empty version 33 history.
    b.extend(bytes([35,0,0,0,number,0,3,0,0,0,0,0,0,33,0,0,4,0,5,0]))
    b.extend(b'\0\0\0\0\0\xff\xff\0');b.extend(bytes(-len(b)%4))
    struct.pack_into('<I',b,0,at+len(b)+32)
    return bytes(b)


def add(f,person):
    require_context(f)
    if person not in catalog(): raise core.SaveError('请从目录中选择可添加的单位。')
    row=catalog()[person]
    if row['restriction']: raise core.SaveError(row['restriction'])
    existing=[u for u,_ in roster(f) if canonical(u.person)==person]
    if existing: raise core.SaveError(status_label(status(f, person)) + '，无法重复添加。')
    number=next_number(f)
    # Validate flags before constructing an appended record, preserving every old unit.
    work=_recruit(f,row);pool=work.block('UnitPool');tree=work.tree()
    groups=pool_groups(work);party=next((g for g in groups if g[0]==4),None)
    if party is None:
        # During tactical preparation, create the unfielded party list.
        if context(work)!='pre-battle':raise core.SaveError('找不到受支持的队伍分组。')
        at=next((g[1] for g in groups if g[0]>4),pool.end-4)
        body=b'\4\1\0\0'+_record(row,number,at+4)
    else:
        _,header,at,oldrows=party;body=_record(row,number,at)
    new=tree.splice(tree.node_at(pool.start),at,0,body)
    if party is not None:struct.pack_into('<H',new,header+1,len(oldrows)+1)
    result=core.SaveFile(new);rows=roster(result)
    old_ids=[(u.person,g.unit_number) for u,g in roster(work)]
    if [(u.person,g.unit_number) for u,g in rows if u.person!=person] != old_ids:
        raise core.SaveError('操作会意外改变现有单位身份，已拒绝修改。')
    if [(u.person,g.unit_number) for u,g in rows if u.person==person] != [(person,number)]:
        raise core.SaveError('无法读回新增单位，已拒绝修改。')
    return new


def restore(f,person):
    require_context(f)
    if status(f,person) != 'Existing inactive record — restore recruitment':
        raise core.SaveError('此记录无法通过招募操作恢复加入状态。')
    rows=roster(f)
    people=[canonical(u.person) for u,_ in rows]
    if len(people)!=len(set(people)): raise core.SaveError('请先核对现有的重复单位记录。')
    nums=[g.unit_number for _,g in rows]
    if len(nums)!=len(set(nums)): raise core.SaveError('请先修复重复的单位编号。')
    return _recruit(f,catalog()[person]).payload


WITHDRAWN_GROUPS = (5,)


def withdrawn(f, person):
    """Rows for the character in the withdrawn/dead group, if any."""
    want = canonical(person)
    return [(u, g) for kind, _, _, rows in pool_groups(f) if kind in WITHDRAWN_GROUPS
            for u, g in rows if canonical(u.person) == want]


def is_withdrawn(f, person):
    return bool(withdrawn(f, person))


def revive(f, person):
    """Move a withdrawn/dead record back into the active party group."""
    require_context(f)
    hits = withdrawn(f, person)
    if not hits:
        return None
    if len(hits) != 1:
        raise core.SaveError('This character has multiple withdrawn records; review them first.')
    want = canonical(person)
    groups = pool_groups(f)
    if any(canonical(u.person) == want for kind, _, _, rows in groups
           if kind not in WITHDRAWN_GROUPS for u, _ in rows):
        raise core.SaveError('This character already has an active record.')
    if not any(kind == 4 for kind, _, _, _ in groups):
        raise core.SaveError('No active party group to restore the unit into.')
    number = hits[0][1].unit_number
    if any(g.unit_number == number for kind, _, _, rows in groups
           if kind not in WITHDRAWN_GROUPS for _, g in rows):
        raise core.SaveError('That unit number is already used by another active unit.')
    pool = f.block('UnitPool'); tree = f.tree()
    body = bytearray(b'\0')
    for kind, _, _, rows in groups:
        if kind in WITHDRAWN_GROUPS:
            keep = [(u, g) for u, g in rows if canonical(u.person) != want]
            if not keep:
                continue
        elif kind == 4:
            keep = list(rows) + list(hits)
        else:
            keep = rows
        body.append(kind); body.extend(struct.pack('<H', len(keep)))
        body.extend(bytes(-(pool.start + 4 + len(body)) % 4))
        for u, _ in keep:
            new_start = pool.start + 4 + len(body)
            body.extend(tree.copy_object(tree.node_at(u.start), new_start))
    body.append(255); body.extend(bytes(-(pool.start + 4 + len(body)) % 4))
    new = tree.splice(tree.node_at(pool.start), pool.start + 4,
                      pool.end - pool.start - 4, body)
    result = core.SaveFile(new)
    if withdrawn(result, want):
        raise core.SaveError('The withdrawn record did not leave the withdrawn list.')
    moved = [(u, g) for kind, _, _, rows in pool_groups(result) if kind == 4
             for u, g in rows if canonical(u.person) == want]
    if len(moved) != 1:
        raise core.SaveError('The restored record did not read back in the party.')
    old = sorted((u.person, g.unit_number) for kind, _, _, rows in groups
                 if kind not in WITHDRAWN_GROUPS for u, g in rows)
    active = sorted((u.person, g.unit_number) for kind, _, _, rows in pool_groups(result)
                    if kind not in WITHDRAWN_GROUPS for u, g in rows)
    if active != sorted(old + [(moved[0][0].person, number)]):
        raise core.SaveError('Existing unit identities changed; nothing applied.')
    before = tree.copy_object(tree.node_at(hits[0][0].start), 0)
    newtree = result.tree()
    after = newtree.copy_object(newtree.node_at(moved[0][0].start), 0)
    if before != after:
        raise core.SaveError('The restored record changed; nothing applied.')
    return new


def renumber(f,person,number):
    require_context(f)
    if (context(f) != 'free-time' or [g[0] for g in pool_groups(f)] != [4]
            or any(f.payload[u.start+4:u.start+8] != b'\x24\0\0\0' for u,_ in roster(f))):
        raise core.SaveError('请使用自由行动存档修改编号。战斗中的单位引用无法重写。')
    if type(number) is not int or not MIN_NUMBER<=number<=MAX_NUMBER:
        raise core.SaveError('单位编号须为 1 至 254 的整数。')
    rows=roster(f);hits=[(u,g) for u,g in rows if u.person==person]
    if len(hits)!=1: raise core.SaveError('找不到唯一的当前单位记录。')
    u,g=hits[0];old=g.unit_number
    if number==old:return bytearray(f.payload)
    if sum(canonical(v.person)==canonical(person) for v,_ in rows)>1:
        raise core.SaveError('此单位有多条当前记录，请核对后再修改编号。')
    if any(x.unit_number==number for _,x in rows): raise core.SaveError('该编号已被另一单位使用。')
    refs=_references(f,rows)
    if any(allies for _,_,allies in refs):
        raise core.SaveError('此存档的坐骑友好度引用尚未确认，无法修改单位编号。')
    if any(owner==number for _,owner,_ in refs): raise core.SaveError('该编号仍被装备记录引用。')
    if sum(x.unit_number==old for _,x in rows)>1 and any(owner==old for _,owner,_ in refs):
        raise core.SaveError('重复编号的装备归属不明，无法安全修改编号。')
    out=bytearray(f.payload);tail=core.tail_at(out,u.start,u.end);out[tail-9]=number
    for at,owner,_ in refs:
        if owner==old:out[at]=number
    checked=roster(core.SaveFile(out))
    if next(x.unit_number for v,x in checked if v.person==person)!=number:
        raise core.SaveError('修改后的单位编号未通过读回校验。')
    return out


def copy_in(src,unit,dst):
    """Guard the existing import path against character and number collisions."""
    require_context(dst)
    if context(dst) != 'free-time' or len(pool_groups(dst)) != 1:
        raise core.SaveError('请使用仅含一个队伍分组的自由行动存档导入单位。')
    if any(canonical(u.person)==canonical(unit.person) for u,_ in roster(dst)):
        raise core.SaveError('目标存档已存在该单位记录。')
    number=next_number(dst)
    gear=core.gear(src,unit)
    if gear is None: raise core.SaveError('无法识别来源单位的身份或装备结构。')
    if gear.ride or gear.legion:
        raise core.SaveError('请先卸下来源单位的坐骑和军团兵，再导入单位。共享装备需单独分配。')
    work=core.SaveFile(core.copy_unit(src,unit,dst));u=work.units()[-1]
    tail=core.tail_at(work.payload,u.start,u.end);work.payload[tail-9]=number
    roster(work)
    return work.payload
