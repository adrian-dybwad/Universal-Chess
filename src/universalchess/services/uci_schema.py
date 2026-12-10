# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Probe a UCI engine for its options and build an editable schema.

This replaces hand-written per-engine schemas. An engine advertises its options
during the UCI handshake, and python-chess parses those into
``chess.engine.Option`` (name, type, default, min, max, var, ``is_managed()``).
This module maps that live description into the :class:`ProfileField` schema the
web editor renders and validates, so every engine -- catalog or custom -- gets a
configuration form with no per-engine curation and no shipped ``.uci`` files.

Two enhancements sit on top of the raw probe:

* File-backed string options (e.g. Maia's ``WeightsFile``) become a dropdown of
  installed files instead of a bare text box. The mechanism is generic: a
  string option whose default resolves to a real file is turned into a picker of
  its sibling files (same suffix), so a future engine with an analogous option
  is handled without new code. A small :data:`_FILE_OPTION_OVERRIDES` registry
  covers cases the heuristic cannot see (e.g. an engine whose default is
  ``<autodiscover>`` rather than a concrete path).
* :func:`seed_config` generates a writable ``.uci`` on first use by probing the
  engine: a ``[Default]`` (max strength), a derived ``<n> ELO`` ladder when the
  engine exposes ``UCI_Elo``, or one section per installed file for a Maia-style
  net picker. This is what replaces shipping curated ``.uci`` files -- the app
  regenerates them uniformly per engine, so there is no drift.
"""

import configparser
import glob
import os
import pathlib
import threading
from collections.abc import Callable

from universalchess.board.logging import log
from universalchess.board.settings import CORRUPT_CONFIG_ERRORS
from universalchess.paths import CONFIG_DIR, ENGINES_DIR, get_engine_path
from universalchess.services import engine_profiles, profile_labels
from universalchess.services.engine_profiles import ProfileField, ProfileGroup
from universalchess.services.engine_registry import (
    LOAD_FAILURE_BINARY_MISSING,
    LOAD_FAILURE_UNKNOWN,
    EngineLoadError,
    get_engine_registry,
)
from universalchess.utils.safe_path import safe_under_base

__all__ = [
    "EngineProbeError",
    "build_groups",
    "catalog_label_keys",
    "default_label_keys",
    "derive_sections",
    "get_schema",
    "has_seeded_profiles",
    "help_for",
    "is_info_option",
    "label_projection",
    "option_to_field",
    "profile_label_keys",
    "projection_for_engine",
    "reconcile_config",
    "requires_for",
    "reset_config",
    "seed_config",
    "unit_for",
]

# UCI option names (compared case-insensitively) that select playing strength.
# Grouped first in the form so the primary knob is prominent. ``personality`` is
# here because an engine offering one chooses how it plays through it -- Rodent's
# styles run from beginner to grandmaster -- so it belongs beside the Elo rather
# than among the tuning knobs.
_STRENGTH_NAMES = frozenset(
    {"uci_limitstrength", "uci_elo", "skill level", "strength", "personality"}
)

from universalchess.services.engine_defaults import RESOURCE_NAMES, SYZYGY_NAMES

# Informational string options the UCI protocol (and engines) expose for the GUI
# to display, not edit. ``UCI_EngineAbout`` is the standard; names ending in
# ``about`` cover engine-specific aliases. Writing them via setoption is not
# meaningful, so the editor shows them as read-only linkified text.
_INFO_OPTION_EXACT = frozenset({"uci_engineabout", "copyright"})


def is_info_option(name: str) -> bool:
    """Return whether ``name`` is a display-only informational UCI option.

    Matched case-insensitively: the official ``UCI_EngineAbout``, ``Copyright``,
    and any option whose name ends with ``about`` (after stripping spaces).
    """
    if not isinstance(name, str) or not name:
        return False
    compact = name.casefold().replace(" ", "")
    return compact in _INFO_OPTION_EXACT or compact.endswith("about")


def _file_option_overrides() -> dict[str, dict[str, tuple[str, str]]]:
    """Build the file-option override registry from the engine catalog.

    Some engines report a non-path default (e.g. lc0/Maia's ``<autodiscover>``),
    so the generic path heuristic in :func:`enumerate_file_choices` cannot infer
    which installed files the option can point at. Such an engine declares its net
    in the catalog as an ``EngineDefinition.required_net`` (option name +
    subdirectory + glob). Deriving the override map from that single declaration
    -- instead of hardcoding the same paths here -- keeps the net picker and the
    installed/repair health checks (``EngineManager.has_required_nets``) from ever
    disagreeing about where the nets live.

    Returns ``{engine_name: {option_name: (subdir, glob)}}``. The import is lazy
    to avoid a module-load dependency on the (heavy) engine manager and any import
    cycle; the catalog is a process constant, so this is cheap to recompute.
    """
    from universalchess.managers.engine_manager import ENGINES

    overrides: dict[str, dict[str, tuple[str, str]]] = {}
    for name, engine in ENGINES.items():
        net = getattr(engine, "required_net", None)
        if net is not None:
            overrides[name] = {net.option_name: (net.subdir, net.glob)}
    return overrides


# Descriptions for common UCI options, keyed by the option name lower-cased.
# The UCI handshake carries no help text, so these supply the inline hint / info
# tooltip the web editor renders. Kept to widely-standard options whose meaning
# is stable across engines; anything not listed simply shows no hint (never an
# invented one). Engine-specific text goes in _ENGINE_OPTION_HELP below.
_OPTION_HELP: dict[str, str] = {
    "uci_limitstrength": (
        "Cap playing strength at the target Elo below. When off, the engine plays "
        "at full strength and the Elo setting is ignored."
    ),
    "uci_elo": ("Target playing strength in Elo. Only applied when Limit strength is on."),
    "skill level": "Playing strength on the engine's own scale; higher is stronger.",
    "hash": (
        "Memory (MB) for the engine's transposition table. Larger can strengthen "
        "play but uses more RAM. Applies to every section."
    ),
    "threads": (
        "CPU threads the engine searches with. More can strengthen play on a "
        "multi-core device. Applies to every section."
    ),
    "contempt": (
        "Bias against draws. Positive values make the engine avoid draws and play "
        "more ambitiously; negative values accept draws more readily."
    ),
    "move overhead": (
        "Time buffer (ms) reserved each move for communication and GUI lag, so the "
        "engine does not overstep on the clock. Shared across engines unless one "
        "opts out."
    ),
    "ownbook": "Use the engine's built-in opening book when one is available.",
    "bookfile": "Opening book file the engine plays its first moves from.",
    "syzygypath": "Folder containing Syzygy endgame tablebases for perfect endgame play.",
    "syzygyprobelimit": (
        "Largest number of pieces at which the engine probes the shared tablebases. "
        "5 matches the optional 3–5-piece set."
    ),
    "syzygyprobedepth": (
        "Minimum remaining search depth before the engine probes tablebases during search."
    ),
    "syzygy50moverule": (
        "Honour the 50-move draw rule when probing tablebases. Off reports the "
        "theoretical result ignoring that limit."
    ),
    "weightsfile": (
        "Neural network weights file. Different nets play at different strengths and styles."
    ),
    "personality": "Playing-style personality provided by the engine.",
}

# Options whose value the engine ignores unless another option is switched on,
# keyed by the option name lower-cased. The UCI handshake describes options one
# at a time and says nothing about dependencies between them, so the one that
# matters is declared here -- beside the help text above that already states the
# rule in prose -- rather than special-cased per engine or per consumer. It is
# carried onto ProfileField.requires, so the label projection, and anything else
# that needs to know which stored values the engine is disregarding, reads a
# single declaration.
_OPTION_REQUIRES: dict[str, str] = {
    "uci_elo": "UCI_LimitStrength",
}

# What an int option's number measures, keyed by the option name lower-cased.
# Declared only where the bare number would not say: a label term of "1400" does
# not read as a rating, whereas Hash's 256 needs no help from a picker row. One
# entry serves every engine that advertises the option.
_OPTION_UNIT: dict[str, str] = {
    "uci_elo": "ELO",
}

# Engine-specific descriptions, keyed by engine name then option name (lower-cased).
# These take precedence over _OPTION_HELP for the same option, for cases where an
# option means something more specific for one engine than the generic text.
_ENGINE_OPTION_HELP: dict[str, dict[str, str]] = {
    "maia": {
        "weightsfile": (
            "Maia neural net for a target rating. Each net mimics human play at "
            "roughly that Elo, so this is Maia's strength selector."
        ),
    },
}

# ELO ladder granularity for seeded strength profiles.
_ELO_STEP = 200

# Types python-chess reports for free-text/file options.
_TEXT_TYPES = frozenset({"string", "file", "path"})

FileChoices = Callable[[object], list[str] | None]


class EngineProbeError(RuntimeError):
    """Raised when an engine cannot be launched/probed for its UCI options.

    Carries the classified ``reason_code`` (see
    :mod:`universalchess.services.engine_registry`) and a short, path-free
    ``detail`` token. Both exist so callers can tell a missing binary apart from
    one that is present but will not start: those look identical to a user
    otherwise, which is how an engine came to show an "Installed" badge and a
    "not installed" editor message on the same page.
    """

    def __init__(
        self,
        message: str,
        *,
        reason_code: str = LOAD_FAILURE_UNKNOWN,
        detail: str | None = None,
    ):
        super().__init__(message)
        self.reason_code = reason_code
        self.detail = detail


def _file_suffix(path: str) -> str:
    """Return the full compound suffix of a filename (e.g. ``.pb.gz``).

    Compound suffixes matter because net files are commonly ``*.pb.gz``; matching
    only the last suffix (``.gz``) would also pull in unrelated ``.gz`` files.
    """
    return "".join(pathlib.Path(os.path.basename(path)).suffixes)


def enumerate_file_choices(engine_name: str, option: object, engines_dir: str) -> list[str] | None:
    """Return installed files a string option can point at, or None.

    Resolution order: an explicit override entry first, then the generic
    heuristic (string option whose default is an existing file -> its sibling
    files sharing the same suffix). Returns a sorted list, or None when the
    option is not file-backed or nothing matches.
    """
    override = _file_option_overrides().get(engine_name, {}).get(getattr(option, "name", ""))
    if override is not None:
        subdir, pattern = override
        matches = sorted(glob.glob(os.path.join(engines_dir, subdir, pattern)))
        return matches or None

    if getattr(option, "type", None) not in _TEXT_TYPES:
        return None
    default = getattr(option, "default", None)
    if not isinstance(default, str) or not default or not os.path.isfile(default):
        return None
    directory = os.path.dirname(default)
    suffix = _file_suffix(default)
    matches = sorted(
        os.path.join(directory, name) for name in os.listdir(directory) if name.endswith(suffix)
    )
    return matches or None


def help_for(engine_name: str, option_name: str) -> str:
    """Return a human description for an option, or ``""`` when none is known.

    Looks up an engine-specific description first, then the generic registry, both
    keyed case-insensitively (engines report names in varying case). Returns empty
    when nothing is registered -- the editor then shows no hint, rather than an
    invented (and possibly wrong) one.
    """
    key = option_name.lower()
    per_engine = _ENGINE_OPTION_HELP.get(engine_name, {})
    return per_engine.get(key) or _OPTION_HELP.get(key, "")


def requires_for(option_name: str) -> str:
    """Return the option that must be on for ``option_name`` to take effect.

    Empty when the option always applies. Matched case-insensitively; the answer
    is spelled as the UCI standard spells it, since it is used to look up a value
    in a profile. Generic across engines (unlike :func:`help_for`, which has
    per-engine overrides), because the dependency is a property of the standard
    options themselves.
    """
    return _OPTION_REQUIRES.get(option_name.lower(), "")


def unit_for(option_name: str) -> str:
    """Return what an option's number measures, or ``""`` when it needs no unit."""
    return _OPTION_UNIT.get(option_name.lower(), "")


def option_to_field(
    option: object, file_choices: FileChoices | None = None, help: str = ""
) -> ProfileField | None:
    """Map one probed UCI option to a :class:`ProfileField`, or None to skip.

    Skips engine-managed options (python-chess drives MultiPV/Ponder/variant
    itself) and buttons (no persisted value). ``spin`` -> int with the engine's
    bounds, ``check`` -> bool, ``combo`` -> select over its ``var`` values,
    ``string`` -> text or, when it is file-backed, a select of installed files
    with a free-text escape hatch. Informational strings such as
    ``UCI_EngineAbout`` map to ``info`` (display-only). Unknown types degrade to
    text so a novel engine is still editable rather than dropped.

    ``help`` is the description to attach (the probe itself provides none; callers
    resolve it via :func:`help_for`). It is carried through to the web form's
    inline hint / info tooltip. The option's dependency and unit come from the
    registries in this module (:func:`requires_for`, :func:`unit_for`), which are
    generic and so need no caller involvement.
    """
    if getattr(option, "is_managed", None) and option.is_managed():
        return None
    name = option.name
    otype = getattr(option, "type", "string")
    requires = requires_for(name)

    if otype == "button":
        return None
    if otype == "check":
        default = bool(option.default) if option.default is not None else False
        return ProfileField(name, name, "bool", default, help=help, requires=requires)
    if otype == "spin":
        default = int(option.default) if option.default is not None else 0
        return ProfileField(
            name,
            name,
            "int",
            default,
            option.min,
            option.max,
            help=help,
            requires=requires,
            unit=unit_for(name),
        )
    if otype == "combo":
        options = tuple((str(v), str(v)) for v in (option.var or ()))
        default = "" if option.default is None else str(option.default)
        return ProfileField(
            name, name, "select", default, options=options, help=help, requires=requires
        )
    if otype in _TEXT_TYPES:
        default = "" if option.default is None else str(option.default)
        if is_info_option(name):
            # Display-only: the UCI protocol says the GUI should not setoption
            # these (license / about text). Never turn them into a file picker.
            return ProfileField(name, name, "info", default, help=help)
        choices = file_choices(option) if file_choices is not None else None
        if choices:
            opts = tuple((c, os.path.basename(c)) for c in choices)
            return ProfileField(
                name,
                name,
                "select",
                default,
                options=opts,
                allow_custom=True,
                help=help,
                requires=requires,
            )
        return ProfileField(name, name, "text", default, help=help, requires=requires)
    # Unknown/unsupported type: keep it editable as free text rather than lose it.
    default = "" if getattr(option, "default", None) is None else str(option.default)
    return ProfileField(name, name, "text", default, help=help, requires=requires)


def _group_for(field: ProfileField) -> str:
    """Return the form group id for a mapped field."""
    low = field.key.lower()
    if field.type == "info":
        return "about"
    # File-backed selectors (Maia nets) are the strength selector for that engine.
    if low in _STRENGTH_NAMES or (field.type == "select" and field.allow_custom):
        return "strength"
    if low in RESOURCE_NAMES:
        return "resources"
    if low in SYZYGY_NAMES:
        return "syzygy"
    return "advanced"


def build_groups(
    options, *, engine_name: str, engines_dir: str = ENGINES_DIR
) -> tuple[ProfileGroup, ...]:
    """Build the ordered schema groups from an iterable of probed options.

    Pure with respect to the engine (no subprocess): callers pass the probed
    option objects, which keeps this unit testable with fabricated options.
    """

    def choices_for(option: object) -> list[str] | None:
        return enumerate_file_choices(engine_name, option, engines_dir)

    buckets: dict[str, list[ProfileField]] = {
        "strength": [],
        "resources": [],
        "syzygy": [],
        "advanced": [],
        "about": [],
    }
    for option in options:
        field = option_to_field(
            option,
            file_choices=choices_for,
            help=help_for(engine_name, getattr(option, "name", "")),
        )
        if field is None:
            continue
        buckets[_group_for(field)].append(field)

    labels = {
        "strength": "Strength",
        "resources": "Resources",
        "syzygy": "Syzygy",
        "advanced": "Advanced",
        "about": "About",
    }
    groups: list[ProfileGroup] = []
    # About first: informational text (UCI_EngineAbout) should greet the user
    # before strength/tuning knobs, not sit below a long Advanced list.
    for gid in ("about", "strength", "resources", "syzygy", "advanced"):
        if buckets[gid]:
            groups.append(ProfileGroup(gid, labels[gid], tuple(buckets[gid])))
    return tuple(groups)


def _launch_and_read_options(engine_path: str) -> list[object]:
    """Launch the engine and return its advertised UCI options.

    Uses the shared registry so the probe reuses an already-loaded instance when
    possible and never leaves a duplicate process behind. Reading ``options``
    sends nothing to the engine -- the dict is filled during the initial
    handshake -- so probing an engine a game is playing with is safe.

    Reaps the engine afterwards via ``evict_if_unused``. Releasing a shared
    handle deliberately does not quit it (reaping is deferred to a game-teardown
    boundary), but the web process has no such boundary and never calls
    ``evict_unused``, so without this every engine the profile editor opened
    stayed resident until the service restarted.

    Raises:
        EngineProbeError: The engine could not be launched, carrying the
            classified reason and a path-free detail token.

    """
    registry = get_engine_registry()
    handle = None
    try:
        try:
            handle = registry.acquire_or_raise(engine_path)
        except EngineLoadError as load_error:
            raise EngineProbeError(
                str(load_error),
                reason_code=load_error.reason_code,
                detail=load_error.detail,
            ) from load_error
        return list(handle.engine.options.values())
    finally:
        if handle is not None:
            registry.release(handle)
        registry.evict_if_unused(engine_path)


# Cached probe results, keyed by binary identity (see _binary_identity). Guarded by
# _probe_lock, which is also held across the launch itself so a burst of concurrent
# cold requests performs one launch rather than one per request: an unauthenticated
# endpoint reaches this code, so the bound on concurrent engine processes is the
# security-relevant property, not just the cache hit rate.
_probe_cache: dict[tuple[str, int, int], list[object]] = {}
_probe_lock = threading.Lock()


def _binary_identity(engine_path: str) -> tuple[str, int, int] | None:
    """Return a cache key identifying the binary's current contents, or None.

    Keyed on (path, size, mtime_ns) rather than a time-to-live: the advertised
    options change only when the binary changes, so this re-probes a rebuilt or
    reinstalled engine immediately instead of serving stale options until a timer
    expires -- and never re-probes an unchanged one.

    Returns None when the path cannot be stat'd, which keeps unstattable paths out
    of the cache so the launcher still runs and produces the proper
    "binary missing" classification.
    """
    try:
        stat = os.stat(engine_path)
    except OSError:
        return None
    return (engine_path, stat.st_size, stat.st_mtime_ns)


def clear_probe_cache() -> None:
    """Drop all cached probe results.

    Call after an install, repair or removal replaces engine binaries. Binary
    identity already covers an in-place rebuild; this exists for callers that
    would rather not depend on that, and for tests.
    """
    with _probe_lock:
        _probe_cache.clear()


def probe_options(engine_path: str) -> list[object]:
    """Return the engine's advertised UCI options, launching it only if needed.

    A successful probe is cached against the binary's identity, so repeated reads
    of the profile editor do not relaunch the engine. Failures are never cached: a
    transient startup problem must not become permanent, and it must keep raising
    so callers classify it rather than seeing an empty option set.

    Only the raw options are cached, never the groups built from them:
    :func:`build_groups` enumerates selectable net files from disk, so caching its
    output would hide nets added by a later repair or top-up.

    Raises:
        EngineProbeError: The engine could not be launched, carrying the
            classified reason and a path-free detail token.

    """
    identity = _binary_identity(engine_path)
    if identity is None:
        # Unstattable (e.g. missing) binary: let the launcher raise the properly
        # classified error instead of inventing a cached result for it.
        return _launch_and_read_options(engine_path)

    with _probe_lock:
        cached = _probe_cache.get(identity)
        if cached is not None:
            return list(cached)

        options = _launch_and_read_options(engine_path)
        _probe_cache[identity] = list(options)
        return list(options)


def get_schema(
    engine_name: str,
    *,
    engine_path: str | None = None,
    engines_dir: str = ENGINES_DIR,
) -> tuple[ProfileGroup, ...]:
    """Probe ``engine_name`` and return its editable schema groups.

    Raises :class:`EngineProbeError` if the binary is missing or cannot launch.
    """
    path = engine_path or get_engine_path(engine_name)
    if not path:
        raise EngineProbeError(
            f"engine binary not found: {engine_name}",
            reason_code=LOAD_FAILURE_BINARY_MISSING,
        )
    options = probe_options(path)
    return build_groups(options, engine_name=engine_name, engines_dir=engines_dir)


def _elo_ladder(minimum: int | None, maximum: int | None) -> list[int]:
    """Return rounded ELO steps within the engine's own [min, max] range."""
    if minimum is None or maximum is None or maximum < minimum:
        return []
    start = ((minimum + _ELO_STEP - 1) // _ELO_STEP) * _ELO_STEP
    start = max(start, minimum)
    levels = list(range(start, maximum + 1, _ELO_STEP))
    if not levels:
        levels = [maximum]
    return levels


def default_label_keys(groups: tuple[ProfileGroup, ...]) -> tuple[str, ...]:
    """Return the label keys to project a profile through when none is declared.

    The axes the seeding varies, in schema order: the engine's file-backed
    strength selectors (Maia's nets) and ``UCI_Elo``. Those are exactly the axes
    :func:`derive_sections` writes sections for, so a
    seeded section always renders a term and no section is labelled by something
    the ladder does not vary. A cross-check test pins the two together.

    Gate options are excluded: an option that exists to switch another one on
    (``UCI_LimitStrength``) says nothing on its own, and the option it gates
    already reports its own suppression.
    """
    fields = [field for group in groups for field in group.fields]
    gates = {field.requires.casefold() for field in fields if field.requires}
    keys = [
        field.key
        for field in fields
        if field.key.casefold() not in gates
        and ((field.type == "select" and field.allow_custom) or field.key.casefold() == "uci_elo")
    ]
    return profile_labels.resolve_keys(keys, fields)


def catalog_label_keys(engine_name: str) -> tuple[str, ...]:
    """Return the engine catalog's declared label keys, empty when none.

    An engine declares :class:`~universalchess.services.profile_labels.ProfileLabel`
    only when the probe cannot say which of its options selects strength: Rodent
    chooses its playing style through a combo, which the derived keys skip because
    a combo is as likely to hold a castling notation as a strength. The import is
    lazy for the reason :func:`_file_option_overrides` explains: the catalog is a
    process constant, and the engine manager is heavy.
    """
    from universalchess.managers.engine_manager import ENGINES

    engine = ENGINES.get(engine_name)
    label = getattr(engine, "profile_label", None) if engine is not None else None
    return tuple(label.keys) if label is not None else ()


def profile_label_keys(engine_name: str, groups: tuple[ProfileGroup, ...]) -> tuple[str, ...]:
    """Return the label keys to project ``engine_name``'s profiles through.

    The catalog declaration wins where there is one, validated against the probe
    so an engine update that dropped an option cannot leave the label built from
    keys the binary no longer has. Whatever the declaration cannot supply falls
    back to the axes the schema exposes, so a declaration that resolves to
    nothing degrades to a derived label rather than to no label at all.
    """
    fields = tuple(field for group in groups for field in group.fields)
    declared = profile_labels.resolve_keys(catalog_label_keys(engine_name), fields)
    return declared or default_label_keys(groups)


def label_projection(
    engine_name: str,
    groups: tuple[ProfileGroup, ...],
    uci_path: str | None = None,
) -> profile_labels.LabelProjection:
    """Resolve how ``engine_name``'s profiles are labelled on this install.

    Three sources, most specific first: the install's own selection in
    ``[DEFAULT] ProfileLabel`` of its ``.uci``, the catalog declaration, and the
    axes the probe exposes. Each is validated against the probed schema, so a
    selection naming an option this binary does not advertise is dropped rather
    than rendered as an empty term.

    The catalog/derived keys are also kept as the projection's fallback, because
    a selection can be valid and still describe nothing about a given profile:
    ``Hash`` is advertised by the engine but stored in the shared ``[DEFAULT]``
    section, so selecting it alone would label every profile with the empty
    string and leave the picker with nothing to distinguish its rows.

    ``uci_path`` is the engine's config; it defaults to the writable path for
    ``engine_name`` and is a parameter so callers that already resolved it (and
    tests) do not repeat the lookup.
    """
    fields = tuple(field for group in groups for field in group.fields)
    fallback = profile_label_keys(engine_name, groups)
    path = uci_path if uci_path is not None else config_path_for(engine_name)
    selected = profile_labels.resolve_keys(engine_profiles.read_label_keys(path), fields)
    return profile_labels.LabelProjection(
        keys=selected or fallback, fields=fields, fallback=fallback
    )


def projection_for_engine(
    engine_name: str, uci_path: str | None = None
) -> profile_labels.LabelProjection:
    """Return ``engine_name``'s label projection, empty when it cannot be probed.

    The convenience form of :func:`label_projection` for the label and picker
    callers, which have an engine name and no schema in hand. The probe is cached
    per binary, so repeated calls cost a schema build rather than a launch.

    An engine that will not probe yields a projection with no keys: its profiles
    then label as their ids, which is honest, where guessing a rendering from an
    unknown schema would put an unverified strength in the picker and the PGN.
    """
    try:
        groups = get_schema(engine_name)
    except (EngineProbeError, EngineLoadError) as e:
        log.warning("[uci_schema] Cannot probe %s for labels: %s", engine_name, e)
        return profile_labels.LabelProjection(keys=())
    return label_projection(engine_name, groups, uci_path)


def _find_option(options, name_lower: str):
    """Return the probed option whose name matches (case-insensitive), or None."""
    for option in options:
        if option.name.lower() == name_lower:
            return option
    return None


def _strength_file_option(
    options, engine_name: str, engines_dir: str
) -> tuple[str | None, list[str] | None]:
    """Return the file-backed option that selects strength and its files.

    An engine can advertise several file-backed options -- a net or personality
    selector alongside an opening book -- and handshake order says nothing about
    which one is the strength axis, so the catalog's label declaration decides
    when there is one. Falls back to the first option with installed files, which
    is right for every engine that has only one. Returns ``(None, None)`` when the
    engine has no file-backed option or none of its files are installed.
    """
    declared = {key.casefold() for key in catalog_label_keys(engine_name)}
    fallback: tuple[str | None, list[str] | None] = (None, None)
    for option in options:
        choices = enumerate_file_choices(engine_name, option, engines_dir)
        if not choices:
            continue
        if option.name.casefold() in declared:
            return option.name, choices
        if fallback == (None, None):
            fallback = (option.name, choices)
    return fallback


def derive_sections(
    options, *, engine_name: str, engines_dir: str = ENGINES_DIR
) -> list[tuple[str, dict[str, str]]]:
    """Derive the ordered ``(id, values)`` list to seed a fresh config.

    Every section is identified by a generated id (see
    ``engine_profiles.new_profile_id``) except the reserved ``Default``, which
    stays a literal. What a section *means* is its values; the label the user
    reads is projected from them (:mod:`universalchess.services.profile_labels`),
    so nothing has to be re-derived from an identity.

    One section is emitted per rung of every axis the engine exposes: one per
    installed file for a file-backed selector (Maia's nets) and one per rung of
    the ``UCI_Elo`` ladder. Both, when the engine has both -- the file branch used
    to return before the ladder was generated, so an engine with a file-backed
    selector had no Elo rungs at all. The axes are seeded side by side rather than
    crossed: a cross product of ten personality files and eleven Elo rungs is 110
    rows nobody can pick from, and a profile combining two axes (``Defender: 1700
    ELO``) is now representable, so it can be composed on demand by editing one.

    ``Default`` means "as the engine comes": the strength cap off where the engine
    has one. It selects a file only when the file axis is itself a strength ladder
    -- Maia's nets are named for the rating they mimic, and there Default copies
    the middle rung so a fresh install is neither weakest nor strongest. For an
    unrated axis (a set of playing-style files) it selects none, because the
    alphabetically middle style is not a default in any sense.
    """
    has_limit = _find_option(options, "uci_limitstrength") is not None
    default_values: dict[str, str] = {}
    if has_limit:
        default_values["UCI_LimitStrength"] = "false"

    rungs: list[dict[str, str]] = []

    file_name, file_choices = _strength_file_option(options, engine_name, engines_dir)
    if file_name and file_choices:
        rated = [
            path for path in file_choices if profile_labels.rating_in_filename(path) is not None
        ]
        if len(rated) == len(file_choices):
            default_values[file_name] = file_choices[len(file_choices) // 2]
        for path in file_choices:
            rungs.append({**default_values, file_name: path})

    elo_option = _find_option(options, "uci_elo")
    if elo_option is not None:
        for elo in _elo_ladder(elo_option.min, elo_option.max):
            values = dict(default_values)
            if has_limit:
                values["UCI_LimitStrength"] = "true"
            values["UCI_Elo"] = str(elo)
            rungs.append(values)

    sections: list[tuple[str, dict[str, str]]] = [
        (engine_profiles.SEEDED_DEFAULT_PROFILE, default_values)
    ]
    taken = [engine_profiles.SEEDED_DEFAULT_PROFILE]
    for values in rungs:
        section_id = engine_profiles.new_profile_id(taken)
        taken.append(section_id)
        sections.append((section_id, values))
    return sections


def config_path_for(engine_name: str) -> str | None:
    """Return the writable ``.uci`` path for an engine under the config dir.

    ``engine_name`` may be request-derived, so it is contained under the engines
    config dir via ``safe_under_base`` before being used as a filesystem path.
    Returns ``None`` when the name is empty or would escape that directory (the
    ``.uci`` is a regular file, never a symlink, so the realpath-based guard is
    appropriate here, unlike engine binaries).
    """
    return safe_under_base(os.path.join(CONFIG_DIR, "engines"), f"{engine_name}.uci")


def has_seeded_profiles(
    engine_name: str,
    *,
    config_path: str | None = None,
) -> bool:
    """Report whether a usable profile ladder exists on disk, without probing.

    The engines list renders every catalog engine at once, so it cannot answer
    "is this engine actually usable?" by launching them -- that would be one
    process per card. The seeded ``.uci`` is standing proof that a probe once
    succeeded, and a stat plus a small ini parse costs nothing.

    A file carrying only ``[DEFAULT]`` does not count: ``seed_config`` always
    writes that section, so its presence proves nothing about the probe, and a
    Default-only file is the known stuck state that "Reset profiles" exists to
    heal. An unreadable file does not count either and does not raise -- this is
    called once per card while rendering the list, where a parse error would
    cost the whole page instead of flagging one engine.
    """
    path = config_path or config_path_for(engine_name)
    if not path or not os.path.exists(path):
        return False
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    try:
        parser.read(path, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        log.warning("[uci_schema] Unreadable config for %s at %s", engine_name, path)
        return False
    return bool(parser.sections())


def seed_config(
    engine_name: str,
    *,
    engine_path: str | None = None,
    config_path: str | None = None,
    engines_dir: str = ENGINES_DIR,
) -> str:
    """Generate the writable config for ``engine_name`` if it does not exist.

    Idempotent: an existing file is left untouched (so user edits survive). On a
    fresh install it probes the binary and writes the derived strength sections.
    Hash/Threads come from app-wide shared defaults, not from this file.
    Returns the config path.

    Raises :class:`EngineProbeError` if the binary is missing or cannot launch,
    or if ``engine_name`` is empty/escapes the engines config dir (no
    ``config_path`` override was given for a name that fails containment).
    """
    path = config_path or config_path_for(engine_name)
    if path is None:
        raise EngineProbeError(f"invalid engine name: {engine_name!r}")
    if os.path.exists(path):
        return path

    binary = engine_path or get_engine_path(engine_name)
    if not binary:
        raise EngineProbeError(
            f"engine binary not found: {engine_name}",
            reason_code=LOAD_FAILURE_BINARY_MISSING,
        )

    options = probe_options(binary)
    sections = derive_sections(options, engine_name=engine_name, engines_dir=engines_dir)

    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser["DEFAULT"] = {}
    for name, values in sections:
        parser[name] = dict(values)

    engine_profiles.atomic_write_config(parser, path)
    log.info(
        "[uci_schema] Seeded config for %s at %s (%d sections)", engine_name, path, len(sections)
    )
    return path


_strength_sections: dict[str, list[dict]] = {}

# What producing an engine's config raises when the engine is unavailable:
# a missing or unlaunchable binary, or a config that cannot be written.
_SEED_FAILURES = (EngineProbeError, OSError)


def seeded_config_path(engine_name: str) -> str | None:
    """Return the config an engine-backed player reads at game start, seeding it first.

    The one resolver for every player and assistant that runs an engine. The
    config must be generated here rather than only read: the packaged Stockfish
    is never installed through the app, so on a fresh install nothing else may
    have written it, and a player that only read it started its engine with no
    options -- neither the selected strength nor the shared Hash/Threads/Syzygy
    settings merged into it.

    Returns None, logging a warning, when the config cannot be generated; the
    engine then plays at its built-in defaults.
    """
    try:
        return seed_config(engine_name)
    except _SEED_FAILURES as e:
        log.warning(
            "[uci_schema] Could not generate strength settings for %s; "
            "it plays at its defaults: %s",
            engine_name,
            e,
        )
        return None


# Always offered, whatever the probe returned: Default is the stored strength of
# a freshly configured player, so a list without it cannot render the current
# selection.
_DEFAULT_SECTION = {"value": "Default", "label": "Default"}


def strength_sections_for_engine(engine_name: str) -> list[dict]:
    """Return an engine's selectable strength sections as picker rows.

    Sections come from the engine's writable ``config/engines/<name>.uci``,
    generated on first use by probing the binary (:func:`seed_config`) -- no
    ``.uci`` files are shipped. Rows are built by
    :func:`~universalchess.services.engine_profiles.strength_level_choices`, the
    same builder the web editor and the ``/levels`` endpoint use, so the
    on-device picker cannot drift from them.

    An engine that cannot be probed -- a missing binary, or one that will not
    launch -- or whose config cannot be written or parsed yields the Default
    row alone. Listing rungs the engine may not support would be worse than
    listing the one that always resolves. Anything else is a defect and
    raises, uncached, so it is not pinned to Default-only until the next write.

    Cached per engine until that engine's profiles are written, which
    :func:`forget_strength_sections` is registered to observe. The cache exists
    because a miss can cost an engine probe (a process launch) on the menu
    thread.

    Args:
        engine_name: Engine whose config holds the sections.

    Returns:
        Ordered ``{"value", "label"}`` rows. ``value`` is the profile id
        persisted as the player's strength; ``label`` is the text projected from
        that profile's own option values (an uncapped ``Default`` shows as
        ``"Default (Unlimited)"``). The id is opaque, so a picker must show the
        label -- a row rendered from ``value`` reads as ``Profile-a1b2c3``.

    """
    if engine_name in _strength_sections:
        return _strength_sections[engine_name]

    from universalchess.services.engine_profiles import strength_level_choices

    levels: list[dict] = [dict(_DEFAULT_SECTION)]
    try:
        config_path = seed_config(engine_name)
        choices = strength_level_choices(
            config_path, projection_for_engine(engine_name, config_path)
        )
        if choices:
            levels = choices
        if not any(level["value"] == "Default" for level in levels):
            levels.insert(0, dict(_DEFAULT_SECTION))
        log.debug("[uci_schema] Engine %s levels: %s", engine_name, levels)
    except _SEED_FAILURES as e:
        log.warning("[uci_schema] Cannot probe %s for levels: %s", engine_name, e)
    except CORRUPT_CONFIG_ERRORS as e:
        log.warning("[uci_schema] Cannot read the levels for %s: %s", engine_name, e)

    _strength_sections[engine_name] = levels
    return levels


def forget_strength_sections(uci_path: str | None = None) -> None:
    """Drop cached sections so the next call re-reads the engine configs.

    With a ``uci_path``, only that engine's rows are dropped -- rebuilding an
    unrelated engine's rows can require probing its binary. The engine is the
    file's stem, matching how :func:`config_path_for` names it. Without a path,
    every engine's rows are dropped.

    Registered as a profile change listener below, so no caller has to remember
    to invalidate.
    """
    if uci_path is None:
        _strength_sections.clear()
        return
    _strength_sections.pop(pathlib.Path(uci_path).stem, None)


engine_profiles.add_change_listener(forget_strength_sections)


def strength_display_for_engine(engine_name: str, section: str) -> str:
    """Resolve a stored strength ``section`` to the strength the engine plays.

    A player's strength is persisted as the raw section name (e.g. ``Default``),
    but the game card and the PGN must state what the engine actually plays: an
    uncapped ``Default`` as ``Unlimited``, and a net-selected ``Default`` (Maia)
    as the concrete rung it copies (``1500 ELO``). The stored value stays
    ``Default`` either way, so it keeps tracking the engine's own default.

    Seeds the engine's writable config first (a cheap no-op once the file
    exists) and delegates to
    :func:`~universalchess.services.engine_profiles.strength_section_display`.
    If the config cannot be produced -- an unprobeable or missing binary -- the
    stored section is returned unchanged, because inventing a strength would
    name a rung the engine may not have.

    Args:
        engine_name: Engine whose config holds the strength sections.
        section: The stored section name.

    Returns:
        The display strength, or ``section`` if the config is unavailable.

    """
    from universalchess.services.engine_profiles import strength_section_display

    try:
        config_path = seed_config(engine_name)
    except _SEED_FAILURES as e:
        log.warning("[uci_schema] Cannot resolve strength label for %s: %s", engine_name, e)
        return section
    return strength_section_display(
        config_path, section, projection_for_engine(engine_name, config_path)
    )


def strength_elo_for_engine(engine_name: str, section: str) -> int | None:
    """Return the Elo a player's stored strength section plays, or None.

    The numeric counterpart to :func:`strength_display_for_engine`, for callers
    that need to compare strengths rather than show one -- Auto coach selection
    matches a coach to the opponent's rating. Resolved from the section's own
    values, never from its identity: profile identities are generated ids, so a
    number scraped out of one is not an Elo.

    Returns None when the engine cannot be probed/seeded, the section is absent,
    or the section plays uncapped. Callers must treat None as "unknown" and apply
    their own default rather than substituting a number here, which would be a
    fabricated rating.
    """
    from universalchess.services.engine_profiles import strength_section_elo

    if not engine_name or not section:
        return None
    try:
        config_path = seed_config(engine_name)
    except _SEED_FAILURES as e:
        log.warning("[uci_schema] Cannot resolve strength Elo for %s: %s", engine_name, e)
        return None
    return strength_section_elo(config_path, section)


def reset_config(
    engine_name: str,
    *,
    engine_path: str | None = None,
    config_path: str | None = None,
    engines_dir: str = ENGINES_DIR,
) -> str:
    """Delete any existing writable config and seed a fresh one from a probe.

    Used by the profile editor / engine manager "Reset profiles" action to heal
    a stuck Default-only file or discard user edits and restore the derived
    strength ladder. Unlike :func:`seed_config`, an existing file is removed
    first so the next write is never skipped.

    Returns the config path. Raises :class:`EngineProbeError` when the name is
    invalid or the binary cannot be probed (in that case an existing file is
    still removed so a later successful probe can seed cleanly -- leaving a
    known-bad file in place would keep ``seed_config`` skipping forever).
    """
    path = config_path or config_path_for(engine_name)
    if path is None:
        raise EngineProbeError(f"invalid engine name: {engine_name!r}")
    if os.path.exists(path):
        os.remove(path)
        # The removal alone is a change: a probe failure below leaves no file at
        # all, and a cache still holding the old ladder would offer rungs that no
        # longer exist.
        engine_profiles.notify_profiles_changed(path)
        log.info("[uci_schema] Removed config for %s at %s before reset", engine_name, path)
    return seed_config(
        engine_name,
        engine_path=engine_path,
        config_path=path,
        engines_dir=engines_dir,
    )


def _section_setting(
    parser: configparser.ConfigParser,
    values: dict[str, str],
    skip: tuple[str, ...] = (),
) -> str | None:
    """Return a section that already sets every key/value in ``values``.

    The section may set more (a rung the user has also given a Contempt of its
    own is still that rung), which is why this is a subset test rather than
    equality. Sections named in ``skip`` are not candidates.
    """
    for section in parser.sections():
        if section in skip:
            continue
        if all(parser[section].get(key) == value for key, value in values.items()):
            return section
    return None


def reconcile_config(
    engine_name: str,
    *,
    engine_path: str | None = None,
    config_path: str | None = None,
    engines_dir: str = ENGINES_DIR,
) -> str:
    """Add any missing strength sections/keys to the config, preserving edits.

    :func:`seed_config` only writes when the config is absent, so once a config
    exists it never reflects a later change to the on-disk net set. After a
    repair or top-up fetches nets, the existing config is stale in two ways: it
    lacks sections for the newly present nets, and a config first seeded while
    the engine had no nets even has an empty ``[Default]`` (no net selected).
    This reconciles the config with the CURRENT binary + nets:

    * absent config -> a full :func:`seed_config`.
    * present config -> add a section for every rung the current layout should
      have and that the file does not already hold, and fill in any missing key
      of the reserved ``Default`` (e.g. its net), but NEVER overwrite a value
      already in the file, so user edits survive.

    "Already holds" is decided by values, not by identity: section ids are
    generated, so a fresh derivation names the same rungs differently every time
    and matching by id would append the entire ladder again on every repair. A
    rung counts as present when some section already sets everything the rung
    sets -- which is also what keeps a legacy named section (``[1600 ELO]``) from
    being duplicated by the id-based rung that means the same thing. ``Default``
    is matched by its literal name, since it is a reserved id and its meaning is
    positional rather than a set of values.

    It only adds; it does not prune sections whose net was removed -- a
    deliberately conservative choice, since pruning could delete user-authored
    sections. The file is rewritten only when something actually changed, so a
    complete config is left byte-identical.

    Documented behavior guarded by tests in ``test_uci_schema.py``: net sections
    fetched after the first seed appear as strength profiles, and a net-less
    ``[Default]`` gets its net filled once nets exist.

    Returns the config path. Raises :class:`EngineProbeError` if the name is
    invalid or the binary is missing/unlaunchable.
    """
    path = config_path or config_path_for(engine_name)
    if path is None:
        raise EngineProbeError(f"invalid engine name: {engine_name!r}")
    if not os.path.exists(path):
        return seed_config(
            engine_name,
            engine_path=engine_path,
            config_path=path,
            engines_dir=engines_dir,
        )

    binary = engine_path or get_engine_path(engine_name)
    if not binary:
        raise EngineProbeError(
            f"engine binary not found: {engine_name}",
            reason_code=LOAD_FAILURE_BINARY_MISSING,
        )

    options = probe_options(binary)
    desired = derive_sections(options, engine_name=engine_name, engines_dir=engines_dir)

    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read(path, encoding="utf-8")

    default_name = engine_profiles.SEEDED_DEFAULT_PROFILE
    changed = False
    for section, values in desired:
        if section == default_name:
            if default_name not in parser:
                parser[default_name] = dict(values)
                changed = True
                continue
            for key, value in values.items():
                if key not in parser[default_name]:
                    parser[default_name][key] = value
                    changed = True
            continue
        if _section_setting(parser, values, skip=(default_name,)) is not None:
            continue
        parser[engine_profiles.new_profile_id(parser.sections())] = dict(values)
        changed = True

    if changed:
        engine_profiles.atomic_write_config(parser, path)
        log.info("[uci_schema] Reconciled config for %s at %s", engine_name, path)
    return path
