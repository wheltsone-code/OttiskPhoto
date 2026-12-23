"""Project data and versioned session storage. No widgets or worker threads."""
from copy import deepcopy
from dataclasses import dataclass, field, fields
import json
import os
import threading
from pathlib import Path
from uuid import uuid4

from .core import Photo, Correction, Layout, EdgeInsets, CardTemplate

# The editor keeps its existing interface; these values belong to its project.
PROJECT_FIELDS = (
    'selected', 'selected_rows', 'selection_anchor', '_selected_instance', 'page',
    'layout', 'correction', 'preview_before', 'sheet_zoom', 'sheet_pan',
    'preview_driver_margins', 'printer_binding', 'global_curve', '_undo_stack',
    '_custom_initialized', '_custom_ratio', '_active_mode', '_mode_settings',
    '_fold_states', '_fold_mode', 'print_sequence', 'panel_ids',
    'booklet_cover_ids', 'booklet_interior_ids', '_booklet_seen',
    '_booklet_initialized', 'booklet_leaves', '_booklet_selected',
    '_booklet_tokens_seen', '_repeat_initialized', '_repeat_ratio',
    '_repeat_sources', '_repeat_source_signature', '_interactive_background',
)


@dataclass
class Project:
    name: str
    uid: str = field(default_factory=lambda: uuid4().hex)
    photos: list[Photo] = field(default_factory=list)
    settings: dict = field(default_factory=dict)
    state: dict = field(default_factory=dict)
    print_options: dict = field(default_factory=dict)
    renderer: object = field(default=None, repr=False)
    missing: list[str] = field(default_factory=list)

    def duplicate(self, name):
        # deepcopy also remaps undo entries to the copied Photo instances.
        photos, state = deepcopy((self.photos, self.state))
        return Project(name, photos=photos, settings=deepcopy(self.settings),
                       state=state, print_options=deepcopy(self.print_options))


_TYPES = {t.__name__: t for t in (Photo, Correction, Layout, EdgeInsets, CardTemplate)}


def encode(value, photo_refs=False):
    if isinstance(value, Photo) and photo_refs:
        return {'$photo': value.uid}
    if type(value).__name__ in _TYPES and type(value) in _TYPES.values():
        return {'$type': type(value).__name__, 'fields': {f.name: encode(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, Path): return {'$path': str(value)}
    if isinstance(value, tuple): return {'$tuple': [encode(v, photo_refs) for v in value]}
    if isinstance(value, set): return {'$set': [encode(v, photo_refs) for v in value]}
    if isinstance(value, list): return [encode(v, photo_refs) for v in value]
    if isinstance(value, dict): return {str(k): encode(v, photo_refs) for k, v in value.items()}
    if value is None or isinstance(value, (str, bool, int, float)): return value
    raise TypeError(f'Unsupported project value: {type(value).__name__}')


def decode(value, photos=None):
    if isinstance(value, list): return [decode(v, photos) for v in value]
    if not isinstance(value, dict): return value
    if '$photo' in value: return photos[value['$photo']]
    if '$path' in value: return Path(value['$path'])
    if '$tuple' in value: return tuple(decode(v, photos) for v in value['$tuple'])
    if '$set' in value: return set(decode(v, photos) for v in value['$set'])
    if '$type' in value:
        kind = _TYPES[value['$type']]
        if kind is Correction and "tone_version" not in value["fields"] and any(
                value["fields"].get(k) for k in ("exposure","shadows","highlights","blacks","whites")):
            value = dict(value, fields=dict(value["fields"], tone_version=1))
        allowed = {f.name for f in fields(kind)}
        return kind(**{k: decode(v, photos) for k, v in value['fields'].items() if k in allowed})
    return {k: decode(v, photos) for k, v in value.items()}


def project_data(project):
    values=dict(project.state)
    if '_undo_stack' in values:
        ids={p.uid for p in project.photos}
        values['_undo_stack'] = [
            step if isinstance(step, dict) else [entry for entry in step if entry[0].uid in ids]
            for step in values['_undo_stack']
            if not isinstance(step, dict) or step['uid'] is None or step['uid'] in ids
        ]
    values['preview_before'] = False
    state = {k: encode(v, photo_refs=True) for k, v in values.items() if k in PROJECT_FIELDS}
    return dict(independent_curves=True, uid=project.uid, name=project.name, photos=encode(project.photos),
                settings=project.settings, state=state, print_options=project.print_options)


def project_from_data(data):
    photos = decode(data['photos'])
    if not data.get('independent_curves'):
        for photo in photos:
            if photo.correction is not None:
                photo.curve = photo.correction.curve
    lookup = {p.uid: p for p in photos}
    state = {k: decode(v, lookup) for k, v in data['state'].items() if k in PROJECT_FIELDS}
    state['preview_before'] = False
    project = Project(str(data['name'])[:120], str(data['uid']), photos,
                      dict(data['settings']), state, dict(data.get('print_options', {})))
    project.missing = [str(p.path) for p in photos if not p.path.is_file()]
    return project


class SessionStore:
    def __init__(self, path=None):
        override = os.environ.get('OTTISK_PHOTO_SESSION')
        # Test/alternate preferences receive a separate session as well.
        preferences = os.environ.get('OTTISK_PHOTO_PREFERENCES')
        default = (Path(preferences).with_suffix('.session.json') if preferences else
                   Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'OttiskPhoto' / 'session.json')
        self.path = Path(path or override or default)
        self.lock = threading.Lock()

    def save(self, projects, active, clean=False):
        data = dict(schema=1, clean=clean, active=active,
                    projects=[project_data(p) for p in projects])
        self.write(json.dumps(data, ensure_ascii=False, allow_nan=False))

    def write(self, text):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix('.writing')
            with temporary.open('w', encoding='utf-8') as stream:
                stream.write(text)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, self.path)

    def load(self, *, recovery_only=False):
        if not self.path.exists(): return None
        if self.path.stat().st_size > 64 * 1024**2: raise ValueError('Session is too large')
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if data.get('schema') != 1: raise ValueError('Unsupported session version')
        if recovery_only and data.get('clean'):
            return None  # Do not stat every original on a clean restart.
        projects = [project_from_data(p) for p in data['projects']]
        if not projects or len({p.uid for p in projects}) != len(projects):
            raise ValueError('Invalid project list')
        return projects, data.get('active'), bool(data.get('clean'))
