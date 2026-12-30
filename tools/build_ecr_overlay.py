r"""Build the ECR Rebalancing overlay for the Gear Search (data/ecr/ecr-overlay.json).

Applies every change in the ECR launcher's recipe (C:\FF7EC\ECR\engine\data\masterdata-patches.json,
"ecr_rebalancing" section, all groups on, default choices) to the UnknownX7 MasterData JSON, using the
launcher's own engine code, and writes only the rows it changes or adds.

It also adds every optional outfit pack the launcher knows (Sailor Barret, Alphreid's Regalia, ...),
whether or not the pack is installed on this machine: the gameplay rows come from the launcher's
reviewed pack code, the same way it adds them when a pack is installed and complete. The optional
weapon packs (Rekka, Bandaged Blade, ...) are added likewise, with their customizations.

The recipe edits server tables by column index; the UnknownX7 JSON lists each row's fields in the same
column order, so column i is the row's i-th property.

Run with the launcher's bundled Python (it has the engine's dependencies):
    C:\FF7EC\ECR\python\python.exe -I tools\build_ecr_overlay.py [ECR root] [MasterData dir] [output]
The site runs this itself when the recipe or the launcher's engine code has changed since the overlay
was built (Services/EcrOverlayStore.cs).
"""
import argparse
import copy
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
ecr_root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(r'C:\FF7EC\ECR')
master_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / 'external/UnknownX7/FF7EC-Data/MasterData/gl'
output = Path(sys.argv[3]) if len(sys.argv) > 3 else HERE / 'data/ecr/ecr-overlay.json'

sys.path.insert(0, str(ecr_root))
from engine import masterdata_patches as mp  # noqa: E402

recipe_path = ecr_root / 'engine/data/masterdata-patches.json'
recipe_bytes = recipe_path.read_bytes()
recipe = json.loads(recipe_bytes.decode('utf-8-sig'))
section = recipe['ecr_rebalancing']
work = {'tables': {}, 'ecr_rebalancing': copy.deepcopy(section)}
mp._rebalance(work, True, {}, set())

# The recipe and every engine module (the packs are code): EcrOverlayStore.cs hashes them the same way.
sources = hashlib.sha256()
for source in [recipe_path, *sorted((ecr_root / 'engine').glob('*.py'), key=lambda path: path.name)]:
    sources.update(f'{source.name}:{hashlib.sha256(source.read_bytes()).hexdigest()}\n'.encode())


def file_name(table):
    return ''.join(part.capitalize() for part in table[2:].split('_'))


tables, fields, keys = {}, {}, {}
warnings = []


def load(table):
    if table in tables:
        return
    path = master_dir / f'{file_name(table)}.json'
    rows = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else []
    fields[table] = list(rows[0].keys()) if rows else None
    tables[table] = [list(row.values()) for row in rows]


# Optional weapon packs, installed or not: the launcher's own apply_recipe, told every pack is installed and
# complete and given the stock rows from the JSON. It adds to the recipe, so it runs before the tables load.
from engine import catalogs, costume_poc, kh_buster_sword  # noqa: E402

stock_rows, section_tables = {}, set(work['tables']) | set(work.get('added_rows', {}))


def read_stock(path):
    table = Path(path).stem
    if table not in stock_rows:
        source = master_dir / f'{file_name(table)}.json'
        stock_rows[table] = [list(row.values()) for row in json.loads(source.read_text(encoding='utf-8'))]
    return [list(row) for row in stock_rows[table]]


mp._read_rows = read_stock
catalogs.select = lambda platform, root=None: argparse.Namespace(data=b'')
kh_buster_sword._templates = lambda *args, **kwargs: None
kh_buster_sword._configured_packs = lambda root, definition=None: {'steam': (None, [], {}, '')}
costume_poc.stock_problem = lambda root, pack=None: None
EXCHANGE_TABLES = ('m_shop_item', 'm_reward', 'm_reward_weapon', 'm_reward_set', 'm_reward_set_reward_rel')
optional_weapons = []
stock_weapon_ids = {row[0] for row in read_stock('m_weapon')}
for pack_id in costume_poc.WEAPON_PACKS:
    pack = costume_poc.get_pack(pack_id)
    if pack.WEAPON in stock_weapon_ids:
        warnings.append(f'{pack.TITLE}: weapon id {pack.WEAPON} is already in game data, skipped')
        continue
    kh_buster_sword.apply_recipe(ecr_root, work, section['changes'],
                                 definition=None if pack_id == kh_buster_sword.PACK_ID else pack)
    optional_weapons.append(pack)
for table in EXCHANGE_TABLES:  # how the launcher sells them, not gear
    if table not in section_tables:
        work['tables'].pop(table, None)
        work['added_rows'].pop(table, None)
        work['added_texts'].pop(table, None)

for table in set(work['tables']) | set(work.get('added_rows', {})) | {
        'm_weapon', 'm_weapon_evolve', 'm_weapon_evolve_effect', 'm_weapon_evolve_weapon_skill', 'm_skill_weapon',
        'm_skill_active', 'm_skill_base', 'm_skill_base_level', 'm_skill_effect_group', 'm_skill_effect',
        'm_weapon_rarity', 'm_weapon_upgrade_skill', 'm_skill_trigger_condition_hp',
        'm_skill_trigger_condition_status_count'} | set(mp.CUSTOMIZATION_DETAIL.values()):
    load(table)

changed = {}
for table, spec in work['tables'].items():
    columns = spec['key_columns']
    keys[table] = columns
    lookup = {tuple(row[c] for c in columns): row for row in tables[table]}
    for key, column, originals, replacement in spec['cells']:
        row = lookup.get(tuple(key))
        if row is None or column >= len(row):
            warnings.append(f'{table} {key}: row or column {column} missing')
            continue
        if row[column] != replacement and row[column] not in originals:
            warnings.append(f'{table} {key} col {column}: found {row[column]!r}, expected {originals!r}')
        row[column] = replacement
        changed.setdefault(table, {})[tuple(key)] = row

added, row_index = {}, {}


def add(table, row):
    load(table)
    # Two packs, or a pack and the recipe, can add the same row (a shared support): keep the first, as the
    # launcher does (_add_offline_rows), and warn if they differ.
    columns = work['tables'].get(table, {}).get('key_columns') or costume_poc.COMPOSITE_KEYS.get(table, [0])
    if table not in row_index:
        row_index[table] = {tuple(r[c] for c in columns): r for r in tables[table]}
    key = tuple(row[c] for c in columns)
    existing = row_index[table].get(key)
    if existing is not None:
        if list(existing) != list(row):
            warnings.append(f'{table} {list(key)} differs from the row already there, kept the existing one')
        return
    row_index[table][key] = row
    tables[table].append(row)
    added.setdefault(table, []).append(row)


for table, rows in work.get('added_rows', {}).items():
    for row in rows:
        add(table, row)
mp._add_customizations(tables, work, lambda table: tables[table], add)

# Optional outfit packs, installed or not (engine/costume_poc.py apply_recipe, as for a complete pack).
load('m_character_costume')
stock_costumes = {row[0]: row for row in tables['m_character_costume']}
optional_packs = []
for pack_id in costume_poc.PACKS:
    pack = costume_poc.get_pack(pack_id)
    if pack.COSTUME in stock_costumes:
        warnings.append(f'{pack.TITLE}: costume id {pack.COSTUME} is already in game data, skipped')
        continue
    base = stock_costumes.get(pack.BASE)
    if base is None:
        warnings.append(f'{pack.TITLE}: template costume {pack.BASE} is missing, skipped')
        continue
    row = list(base)
    row[0] = pack.COSTUME
    row[2] = pack.COSTUME
    row[9] = pack.TEXT
    row[5:9] = pack.R_ABILITIES
    if pack.RARITY is not None:
        row[12:14] = [pack.RARITY, 100]
    row[14] = pack.COSTUME
    add('m_character_costume', row)
    stock_costumes[pack.COSTUME] = row
    for table, rows in costume_poc._ability_rows(pack=pack_id).items():
        for ability_row in rows:
            add(table, ability_row)  # may be there already: Highwind Legacy reuses the recipe's 26501
    work.setdefault('added_texts', {}).setdefault('m_character_costume', {})[pack.TEXT] = pack.TITLE
    for table, values in costume_poc._ability_texts(pack=pack_id).items():
        work['added_texts'].setdefault(table, {}).update(values)
    optional_packs.append(pack)


def as_object(table, row):
    names = fields.get(table)
    if not names:
        raise SystemExit(f'{table}: no UnknownX7 file to take field names from')
    if len(names) != len(row):
        warnings.append(f'{table}: row {row[:2]} has {len(row)} columns, the JSON {len(names)}')
    return {name: value for name, value in zip(names, row)}


out_tables = {}
for table in sorted(set(changed) | set(added)):
    names = fields[table]
    entry = {}
    if table in changed:
        entry['keys'] = [names[c] for c in keys[table]]
        entry['replace'] = [as_object(table, row) for row in changed[table].values()]
    if table in added:
        entry['add'] = [as_object(table, row) for row in added[table]]
    out_tables[file_name(table)] = entry

# Which weapons each change touches, by the weapon name before the ":" in the change's name.
weapon_rows = json.loads((master_dir / 'Weapon.json').read_text(encoding='utf-8'))
language = json.loads((HERE / 'external/UnknownX7/FF7EC-Data/Localization/en.json').read_text(encoding='utf-8'))
by_name = {}
for weapon in weapon_rows:
    name = language.get(str(weapon['NameLanguageId']))
    if name:
        by_name.setdefault(name.strip().lower(), []).append(weapon['Id'])
for costume in json.loads((master_dir / 'CharacterCostume.json').read_text(encoding='utf-8')):
    name = language.get(str(costume['NameLanguageId']))
    if name:
        by_name.setdefault(name.strip().lower(), []).append(f"costume-{costume['Id']}")

groups = {group['id']: group['name'] for group in section['groups']}
changes = []
for change in section['changes']:
    # Gear Search item ids: the weapon id, or "costume-<id>" for an outfit.
    gear_ids = sorted({str(spec['weapon']) for spec in change.get('customizations', ())}
                      | {str(x) for x in by_name.get(change['name'].rsplit(':', 1)[0].split('(')[0].strip().lower(), ())})
    changes.append({'id': change['id'], 'group': groups.get(change['group'], change['group']),
                    'name': change['name'], 'text': change['text'], 'gearIds': gear_ids})
for pack in optional_weapons:
    changes.append({'id': f'optional-{pack.PACK_ID}', 'group': 'Optional Content', 'name': pack.TITLE,
                    'text': 'Optional weapon pack, added when it is installed from the launcher.',
                    'gearIds': [str(pack.WEAPON)]})
for pack in optional_packs:
    changes.append({'id': f'optional-{pack.PACK_ID}', 'group': 'Optional Content', 'name': pack.TITLE,
                    'text': 'Optional outfit pack, added when it is installed from the launcher.',
                    'gearIds': [f'costume-{pack.COSTUME}']})

texts = {str(text_id): value for values in work.get('added_texts', {}).values() for text_id, value in values.items()}
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps({
    'generatedUtc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    'recipeSha256': hashlib.sha256(recipe_bytes).hexdigest(),
    'sourcesSha256': sources.hexdigest(),
    'recipeModifiedUtc': datetime.fromtimestamp(os.path.getmtime(recipe_path), timezone.utc).isoformat(timespec='seconds'),
    'warnings': warnings,
    'changes': changes,
    'texts': texts,
    'tables': out_tables,
}, ensure_ascii=False, indent=1), encoding='utf-8')
print(f'{len(changes)} changes, {sum(len(t.get("replace", [])) for t in out_tables.values())} rows changed, '
      f'{sum(len(t.get("add", [])) for t in out_tables.values())} rows added, {len(warnings)} warnings -> {output}')
