"""Pure-Python custom matchers and allowlists for non-PII and domain detection."""

from __future__ import annotations

import math
import re
try:
    import re._parser as _re_parser
    import re._constants as _re_constants
except ImportError:  # pragma: no cover - Python <3.11 fallback
    import sre_constants as _re_constants  # type: ignore[no-redef]
    import sre_parse as _re_parser  # type: ignore[no-redef]
from collections import deque
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from unicodedata import category

_KIND_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_MAX_PATTERN_LENGTH = 2048
_KOREAN_PARTICLE = re.compile(
    r"(?:님|씨)?(?:에게서|에게|한테서|한테|께서|께|으로|에서|까지|부터|처럼|보다|하고|이며|이랑|"
    r"이었다|입니다|였다|이다|이라는|라는|조차|마저|더러|뿐|아|야|다|"
    r"이|가|은|는|을|를|의|에|와|과|도|만|로|랑)?(?:가|의|은|는|를|도|만)?"
)


def _validate_kind(kind: str, label: str = "kind") -> str:
    if type(kind) is not str or _KIND_NAME.fullmatch(kind) is None:
        raise ValueError(
            f"{label} must use uppercase ASCII letters, digits, and underscores, "
            "starting with a letter"
        )
    return kind


def _is_word_char(char: str) -> bool:
    return char.isalnum() or char == "_" or category(char).startswith("M")


def _casefold_view(text: str) -> tuple[str, list[int] | range, list[int] | range]:
    if text.isascii():
        offsets = range(len(text))
        return text.lower(), offsets, offsets
    folded = text.casefold()
    if len(folded) == len(text):
        offsets = range(len(text))
        return folded, offsets, offsets
    parts: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for index, char in enumerate(text):
        piece = char.casefold()
        parts.append(piece)
        for _ in piece:
            starts.append(index)
            ends.append(index)
    return "".join(parts), starts, ends


_UNICODE_SPACE_RANGES: tuple[tuple[int, int], ...] = (
    (9, 13),
    (28, 32),
    (0x85, 0x85),
    (0xA0, 0xA0),
    (0x1680, 0x1680),
    (0x2000, 0x200A),
    (0x2028, 0x2029),
    (0x202F, 0x202F),
    (0x205F, 0x205F),
    (0x3000, 0x3000),
)
_CASELESS_NON_ASCII_SCRIPTS: tuple[tuple[int, int], ...] = (
    (0x3040, 0x30FF),  # Hiragana & Katakana
    (0x4E00, 0x9FFF),  # CJK Unified Ideographs
    (0xAC00, 0xD7A3),  # Hangul Syllables
)


def _is_caseless_script_range(lo: int, hi: int) -> bool:
    return any(
        s_lo <= lo and hi <= s_hi for s_lo, s_hi in _CASELESS_NON_ASCII_SCRIPTS
    )


@dataclass(frozen=True, slots=True)
class _AtomSet:
    """Approximate character set matched by a regex atom for overlap checks."""

    ranges: tuple[tuple[int, int], ...]
    unicode_digit: bool = False
    unicode_word: bool = False


def _widen_ascii_case(
    ranges: list[tuple[int, int]], ignorecase: bool, *, ascii_mode: bool = False
) -> tuple[tuple[int, int], ...]:
    if not ignorecase:
        return tuple(ranges)
    widened = list(ranges)
    for lo, hi in ranges:
        lo_upper, hi_upper = max(lo, 65), min(hi, 90)
        if lo_upper <= hi_upper:
            widened.append((lo_upper + 32, hi_upper + 32))
        lo_lower, hi_lower = max(lo, 97), min(hi, 122)
        if lo_lower <= hi_lower:
            widened.append((lo_lower - 32, hi_lower - 32))
        if not ascii_mode:
            # Unicode IGNORECASE folds ASCII i/I <-> U+0130/U+0131,
            # k/K <-> U+212A, and s/S <-> U+017F.
            if (lo <= 73 <= hi) or (lo <= 105 <= hi):
                widened.append((0x0130, 0x0131))
            if (lo <= 75 <= hi) or (lo <= 107 <= hi):
                widened.append((0x212A, 0x212A))
            if (lo <= 83 <= hi) or (lo <= 115 <= hi):
                widened.append((0x017F, 0x017F))
    return tuple(widened)


def _range_may_have_unicode_digit(lo: int, hi: int) -> bool:
    if hi < 128:
        return False
    start = max(lo, 128)
    end = min(hi, 0x10FFFF)
    if end - start <= 32:
        return any(chr(cp).isdigit() for cp in range(start, end + 1))
    for non_digit_lo, non_digit_hi in (
        (0x00C0, 0x024F),
        *_CASELESS_NON_ASCII_SCRIPTS,
    ):
        if non_digit_lo <= lo and hi <= non_digit_hi:
            return False
    return True


def _range_may_have_unicode_word(lo: int, hi: int) -> bool:
    if hi < 128:
        return False
    start = max(lo, 128)
    end = min(hi, 0x10FFFF)
    if end - start <= 32:
        return any(chr(cp).isalnum() or cp == 95 for cp in range(start, end + 1))
    return True


def _category_atom(category_code: object, ascii_mode: bool) -> _AtomSet | None:
    if category_code == _re_constants.CATEGORY_DIGIT:
        return _AtomSet(((48, 57),), unicode_digit=not ascii_mode)
    if category_code == _re_constants.CATEGORY_WORD:
        return _AtomSet(
            ((48, 57), (65, 90), (95, 95), (97, 122)),
            unicode_word=not ascii_mode,
        )
    if category_code == _re_constants.CATEGORY_SPACE:
        return _AtomSet(((9, 13), (32, 32)) if ascii_mode else _UNICODE_SPACE_RANGES)
    return None


def _in_atom(items: list[tuple[object, object]], cur_flags: int) -> _AtomSet | None:
    ignorecase = bool(cur_flags & re.IGNORECASE)
    ascii_mode = bool(cur_flags & re.ASCII)
    ranges: list[tuple[int, int]] = []
    unicode_digit = False
    unicode_word = False
    for op, arg in items:
        if op == _re_constants.NEGATE:
            return None
        if op == _re_constants.LITERAL:
            val = int(arg)  # type: ignore[arg-type]
            if ignorecase and val >= 128 and not _is_caseless_script_range(val, val):
                return None
            ranges.append((val, val))
        elif op == _re_constants.RANGE:
            lo, hi = int(arg[0]), int(arg[1])  # type: ignore[index]
            if ignorecase and hi >= 128 and not _is_caseless_script_range(lo, hi):
                return None
            ranges.append((lo, hi))
        elif op == _re_constants.CATEGORY:
            cat = _category_atom(arg, ascii_mode)
            if cat is None:
                return None
            ranges.extend(cat.ranges)
            unicode_digit |= cat.unicode_digit
            unicode_word |= cat.unicode_word
        else:
            return None
    return _AtomSet(
        _widen_ascii_case(ranges, ignorecase, ascii_mode=ascii_mode),
        unicode_digit=unicode_digit,
        unicode_word=unicode_word,
    )


def _atoms_overlap(first: _AtomSet | None, second: _AtomSet | None) -> bool:
    if first is None or second is None:
        return True
    if first.unicode_word and second.unicode_word:
        return True
    if first.unicode_digit and (second.unicode_digit or second.unicode_word):
        return True
    if second.unicode_digit and first.unicode_word:
        return True
    for lo1, hi1 in first.ranges:
        if second.unicode_word and _range_may_have_unicode_word(lo1, hi1):
            return True
        if second.unicode_digit and _range_may_have_unicode_digit(lo1, hi1):
            return True
        for lo2, hi2 in second.ranges:
            if lo1 <= hi2 and lo2 <= hi1:
                return True
    if first.unicode_word or first.unicode_digit:
        for lo2, hi2 in second.ranges:
            if first.unicode_word and _range_may_have_unicode_word(lo2, hi2):
                return True
            if first.unicode_digit and _range_may_have_unicode_digit(lo2, hi2):
                return True
    return False


class _ReDoSHazard(Exception):
    """Internal control-flow signal for a detected catastrophic backtracking hazard."""


@dataclass(frozen=True, slots=True)
class _NodeInfo:
    nullable: bool
    has_var: bool
    has_alt: bool
    has_backref: bool
    zero_width: bool
    lead_atoms: tuple[_AtomSet | None, ...]
    all_atoms: tuple[_AtomSet | None, ...]


_MAX_BUDGET_BITS = 16.0
_MAX_AST_STEPS = 4096
_MAX_AST_DEPTH = 64


def _dedup_atoms(atoms: Iterable[_AtomSet | None]) -> tuple[_AtomSet | None, ...]:
    result: list[_AtomSet | None] = []
    for atom in atoms:
        if atom is None:
            return (None,)
        if atom not in result:
            result.append(atom)
    return tuple(result)


def _union_atoms(atoms: Iterable[_AtomSet | None]) -> _AtomSet | None:
    """Combine atoms into one composite _AtomSet (or None if wildcard/empty)."""
    ranges: list[tuple[int, int]] = []
    unicode_digit = False
    unicode_word = False
    seen = False
    for atom in atoms:
        seen = True
        if atom is None:
            return None
        ranges.extend(atom.ranges)
        unicode_digit |= atom.unicode_digit
        unicode_word |= atom.unicode_word
    if not seen:
        return None
    ranges.sort()
    merged: list[tuple[int, int]] = []
    for lo, hi in ranges:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return _AtomSet(
        tuple(merged), unicode_digit=unicode_digit, unicode_word=unicode_word
    )


def _check_opt_chain(opts: Sequence[_AtomSet | None]) -> None:
    if len(opts) >= 12:
        raise _ReDoSHazard()
    if len(opts) >= 6:
        for target in opts:
            if sum(1 for other in opts if _atoms_overlap(target, other)) >= 6:
                raise _ReDoSHazard()


def _charge_bits(budget: list[float], bits: float) -> None:
    budget[0] += bits
    if budget[0] > _MAX_BUDGET_BITS:
        raise _ReDoSHazard()


def _branch_overlap_fanout(branches: list[_NodeInfo]) -> int:
    """Return the maximum overlapping/nullable ambiguity fanout of a BRANCH."""
    max_fanout = 1
    for i, first in enumerate(branches):
        cluster = 0
        for j, second in enumerate(branches):
            if (
                i == j
                or first.nullable
                or second.nullable
                or any(
                    _atoms_overlap(a, b)
                    for a in first.lead_atoms
                    for b in second.lead_atoms
                )
            ):
                cluster += 1
        if cluster > max_fanout:
            max_fanout = cluster
    return max_fanout


def _merge_opts(
    base: tuple[_AtomSet | None, ...], branches_opts: list[tuple[_AtomSet | None, ...]]
) -> tuple[_AtomSet | None, ...]:
    """Union exiting optional atoms across branches, keeping max count per atom."""
    candidates = ([base] if base else []) + list(branches_opts)
    counts: dict[_AtomSet | None, int] = {}
    for opts in candidates:
        local: dict[_AtomSet | None, int] = {}
        for atom in opts:
            local[atom] = local.get(atom, 0) + 1
        for atom, count in local.items():
            if count > counts.get(atom, 0):
                counts[atom] = count
    merged: list[_AtomSet | None] = []
    for atom, count in counts.items():
        merged.extend([atom] * count)
    if len(merged) > 32:
        raise _ReDoSHazard()
    return tuple(merged)


def _branch_boundary_shift_bits(
    branches: list[_NodeInfo],
    active_var: tuple[_AtomSet | None, ...],
    active_opts: tuple[_AtomSet | None, ...],
) -> float:
    """Return ambiguity bits when an active quantifier/optional can shift across branches."""
    if len(branches) < 2 or (not active_var and not active_opts):
        return 0.0
    active = (*active_var, *active_opts)
    shift_branches = sum(
        1
        for branch in branches
        if branch.nullable
        or any(
            _atoms_overlap(prev, lead)
            for prev in active
            for lead in branch.lead_atoms
        )
    )
    if shift_branches == 0:
        return 0.0
    return math.log2(min(len(branches), shift_branches + 1))


def _analyze_seq(
    items: object,
    cur_flags: int,
    active_var: tuple[_AtomSet | None, ...],
    active_opts: tuple[_AtomSet | None, ...],
    budget: list[float],
    depth: int = 0,
) -> tuple[_NodeInfo, tuple[_AtomSet | None, ...], tuple[_AtomSet | None, ...]]:
    if depth > _MAX_AST_DEPTH:
        raise _ReDoSHazard()
    seq_nullable = True
    seq_has_var = False
    seq_has_alt = False
    seq_has_backref = False
    seq_zero_width = True
    seq_lead_atoms: list[_AtomSet | None] = []
    seq_all_atoms: list[_AtomSet | None] = []
    cur_var = active_var
    cur_opts = active_opts

    for op, arg in items:  # type: ignore[misc]
        info, cur_var, cur_opts = _analyze_node(
            op, arg, cur_flags, cur_var, cur_opts, budget, depth + 1
        )
        seq_has_var |= info.has_var
        seq_has_alt |= info.has_alt
        seq_has_backref |= info.has_backref
        if info.zero_width:
            continue
        seq_zero_width = False
        seq_all_atoms.extend(info.all_atoms)
        if seq_nullable:
            seq_lead_atoms.extend(info.lead_atoms)
        seq_nullable = seq_nullable and info.nullable

    return (
        _NodeInfo(
            nullable=seq_nullable,
            has_var=seq_has_var,
            has_alt=seq_has_alt,
            has_backref=seq_has_backref,
            zero_width=seq_zero_width,
            lead_atoms=_dedup_atoms(seq_lead_atoms),
            all_atoms=_dedup_atoms(seq_all_atoms),
        ),
        cur_var,
        cur_opts,
    )


def _step_fixed_atom(
    atom: _AtomSet | None,
    active_var: tuple[_AtomSet | None, ...],
    active_opts: tuple[_AtomSet | None, ...],
) -> tuple[_NodeInfo, tuple[_AtomSet | None, ...], tuple[_AtomSet | None, ...]]:
    # A fixed atom breaks backtracking only for active quantifiers/optionals disjoint from it.
    next_var = tuple(prev for prev in active_var if _atoms_overlap(prev, atom))
    next_opts = tuple(prev for prev in active_opts if _atoms_overlap(prev, atom))
    return (
        _NodeInfo(False, False, False, False, False, (atom,), (atom,)),
        next_var,
        next_opts,
    )


def _analyze_node(
    op: object,
    arg: object,
    cur_flags: int,
    active_var: tuple[_AtomSet | None, ...],
    active_opts: tuple[_AtomSet | None, ...],
    budget: list[float],
    depth: int = 0,
) -> tuple[_NodeInfo, tuple[_AtomSet | None, ...], tuple[_AtomSet | None, ...]]:
    if depth > _MAX_AST_DEPTH:
        raise _ReDoSHazard()
    budget[1] += 1
    if budget[1] > _MAX_AST_STEPS:
        raise _ReDoSHazard()

    if op == _re_constants.AT:
        return (
            _NodeInfo(True, False, False, False, True, (), ()),
            active_var,
            active_opts,
        )
    if op in (_re_constants.ASSERT, _re_constants.ASSERT_NOT):
        direction, sub = arg  # type: ignore[misc]
        # Lookaheads (direction > 0) evaluate at the exact cursor after active_var/active_opts.
        in_var = active_var if int(direction) > 0 else ()
        in_opts = active_opts if int(direction) > 0 else ()
        sub_info, _, _ = _analyze_seq(sub, cur_flags, in_var, in_opts, budget, depth + 1)
        return (
            _NodeInfo(
                True,
                sub_info.has_var,
                sub_info.has_alt,
                sub_info.has_backref,
                True,
                (),
                (),
            ),
            active_var,
            active_opts,
        )
    if op == _re_constants.LITERAL:
        val = int(arg)  # type: ignore[arg-type]
        ignorecase = bool(cur_flags & re.IGNORECASE)
        ascii_mode = bool(cur_flags & re.ASCII)
        atom = (
            None
            if (ignorecase and val >= 128 and not _is_caseless_script_range(val, val))
            else _AtomSet(
                _widen_ascii_case([(val, val)], ignorecase, ascii_mode=ascii_mode)
            )
        )
        return _step_fixed_atom(atom, active_var, active_opts)
    if op in (_re_constants.NOT_LITERAL, _re_constants.ANY):
        return _step_fixed_atom(None, active_var, active_opts)
    if op == _re_constants.IN:
        atom = _in_atom(arg, cur_flags)  # type: ignore[arg-type]
        return _step_fixed_atom(atom, active_var, active_opts)
    if op == _re_constants.CATEGORY:
        atom = _category_atom(arg, bool(cur_flags & re.ASCII))
        return _step_fixed_atom(atom, active_var, active_opts)
    if op == _re_constants.GROUPREF:
        return (
            _NodeInfo(True, False, False, True, False, (None,), (None,)),
            active_var,
            active_opts,
        )
    if op == _re_constants.GROUPREF_EXISTS:
        _, item_yes, item_no = arg  # type: ignore[misc]
        results = [
            _analyze_seq(item_yes, cur_flags, active_var, active_opts, budget, depth + 1)
        ]
        if item_no is not None:
            results.append(
                _analyze_seq(
                    item_no, cur_flags, active_var, active_opts, budget, depth + 1
                )
            )
        branches = [item[0] for item in results]
        effective_branches = (
            branches
            if item_no is not None
            else [*branches, _NodeInfo(True, False, False, False, True, (), ())]
        )
        fanout = _branch_overlap_fanout(effective_branches)
        shift_bits = _branch_boundary_shift_bits(
            effective_branches, active_var, active_opts
        )
        bits = max(math.log2(fanout) if fanout >= 2 else 0.0, shift_bits)
        if bits > 0.0:
            _charge_bits(budget, bits)
        out_var = _dedup_atoms(
            [
                *(active_var if item_no is None else ()),
                *(a for _, bv, _ in results for a in bv),
            ]
        )
        if len(out_var) > 8:
            raise _ReDoSHazard()
        out_opts = _merge_opts(
            active_opts if item_no is None else (), [bo for _, _, bo in results]
        )
        return (
            _NodeInfo(
                nullable=item_no is None or any(b.nullable for b in branches),
                has_var=any(b.has_var for b in branches),
                has_alt=True,
                has_backref=True,
                zero_width=False,
                lead_atoms=_dedup_atoms(a for b in branches for a in b.lead_atoms),
                all_atoms=_dedup_atoms(a for b in branches for a in b.all_atoms),
            ),
            out_var,
            out_opts,
        )
    if op == _re_constants.SUBPATTERN:
        _, add_flags, del_flags, sub = arg  # type: ignore[misc]
        child_flags = (cur_flags | int(add_flags)) & ~int(del_flags)
        return _analyze_seq(sub, child_flags, active_var, active_opts, budget, depth + 1)
    if op == _re_constants.ATOMIC_GROUP:
        return _analyze_seq(arg, cur_flags, active_var, active_opts, budget, depth + 1)
    if op == _re_constants.BRANCH:
        _, branch_list = arg  # type: ignore[misc]
        results = [
            _analyze_seq(branch, cur_flags, active_var, active_opts, budget, depth + 1)
            for branch in branch_list
        ]
        branches = [item[0] for item in results]
        branch_nullable = any(b.nullable for b in branches)
        lead_atoms = _dedup_atoms(a for b in branches for a in b.lead_atoms)
        all_atoms = _dedup_atoms(a for b in branches for a in b.all_atoms)
        fanout = _branch_overlap_fanout(branches)
        shift_bits = _branch_boundary_shift_bits(branches, active_var, active_opts)
        bits = max(math.log2(fanout) if fanout >= 2 else 0.0, shift_bits)
        if bits > 0.0:
            _charge_bits(budget, bits)
        out_var = _dedup_atoms(a for _, bv, _ in results for a in bv)
        if len(out_var) > 8:
            raise _ReDoSHazard()
        out_opts = _merge_opts((), [bo for _, _, bo in results])
        if fanout >= 2 and lead_atoms:
            out_opts = (*out_opts, _union_atoms(lead_atoms))
            _check_opt_chain(out_opts)
        return (
            _NodeInfo(
                nullable=branch_nullable,
                has_var=any(b.has_var for b in branches),
                has_alt=True,
                has_backref=any(b.has_backref for b in branches),
                zero_width=all(b.zero_width for b in branches),
                lead_atoms=lead_atoms,
                all_atoms=all_atoms,
            ),
            out_var,
            out_opts,
        )
    if op in (
        _re_constants.MAX_REPEAT,
        _re_constants.MIN_REPEAT,
        _re_constants.POSSESSIVE_REPEAT,
    ):
        lo, hi, sub = arg  # type: ignore[misc]
        is_var = hi != lo
        is_rep = hi == _re_constants.MAXREPEAT or hi > 1
        if is_var and is_rep:
            sub_info, _, _ = _analyze_seq(sub, cur_flags, (), (), budget, depth + 1)
            if (
                sub_info.has_var
                or sub_info.has_alt
                or sub_info.has_backref
                or sub_info.nullable
            ):
                raise _ReDoSHazard()
            lead = sub_info.lead_atoms or (None,)
            body = (_union_atoms(sub_info.all_atoms),)
            if active_var and any(
                _atoms_overlap(prev, nxt) for prev in active_var for nxt in lead
            ):
                raise _ReDoSHazard()
            if active_opts and any(
                _atoms_overlap(prev, nxt) for prev in active_opts for nxt in lead
            ):
                _charge_bits(budget, 1.0)
            if lo == 0:
                out_var = _dedup_atoms((*active_var, *body))
                if len(out_var) > 8:
                    raise _ReDoSHazard()
                out_opts = active_opts
            else:
                out_var = body
                out_opts = tuple(
                    o
                    for o in active_opts
                    if any(_atoms_overlap(o, nxt) for nxt in lead)
                )
            return (
                _NodeInfo(
                    nullable=lo == 0 or sub_info.nullable,
                    has_var=True,
                    has_alt=sub_info.has_alt,
                    has_backref=sub_info.has_backref,
                    zero_width=sub_info.zero_width,
                    lead_atoms=lead,
                    all_atoms=body,
                ),
                out_var,
                out_opts,
            )
        if is_var:
            # Optional quantifier (e.g. ?, {0,1}): run body in live state and
            # union skip-path and take-path while charging ambiguity bits.
            sub_info, sub_var, sub_opts = _analyze_seq(
                sub, cur_flags, active_var, active_opts, budget, depth + 1
            )
            lead = sub_info.lead_atoms or (None,)
            own_opt = (_union_atoms(sub_info.all_atoms),)
            if active_var and any(
                _atoms_overlap(prev, nxt) for prev in active_var for nxt in lead
            ):
                _charge_bits(budget, 1.0)
            if active_opts and any(
                _atoms_overlap(prev, nxt) for prev in active_opts for nxt in lead
            ):
                _charge_bits(budget, 1.0)
            if sub_info.nullable:
                _charge_bits(budget, 1.0)
            out_var = _dedup_atoms((*active_var, *sub_var))
            if len(out_var) > 8:
                raise _ReDoSHazard()
            if sub_opts[: len(active_opts)] == active_opts:
                extra_sub = sub_opts[len(active_opts) :]
            else:
                extra_sub = sub_opts
            out_opts = (*active_opts, *extra_sub, *own_opt)
            _check_opt_chain(out_opts)
            return (
                _NodeInfo(
                    nullable=lo == 0 or sub_info.nullable,
                    has_var=True,
                    has_alt=sub_info.has_alt,
                    has_backref=sub_info.has_backref,
                    zero_width=sub_info.zero_width,
                    lead_atoms=sub_info.lead_atoms,
                    all_atoms=sub_info.all_atoms,
                ),
                out_var,
                out_opts,
            )
        # Fixed repetition {k} (including {0} and {1}):
        if lo == 0:
            return (
                _NodeInfo(True, False, False, False, True, (), ()),
                active_var,
                active_opts,
            )
        sub_info, out_var, out_opts = _analyze_seq(
            sub, cur_flags, active_var, active_opts, budget, depth + 1
        )
        if is_rep and (
            sub_info.has_var
            or sub_info.has_alt
            or sub_info.has_backref
            or sub_info.nullable
        ):
            raise _ReDoSHazard()
        return sub_info, out_var, out_opts
    return _step_fixed_atom(None, active_var, active_opts)


def _has_redos_hazard(pattern: str, flags: int = 0) -> bool:
    """Reject catastrophic-backtracking structures in caller regexes.

    Parses the pattern using Python's regex parser so inline comments,
    re.VERBOSE, escapes, character-class ranges, lookarounds, and scoped flags
    are analyzed identically to the regex engine.
    """
    if len(pattern) > _MAX_PATTERN_LENGTH:
        return True
    try:
        parsed = _re_parser.parse(pattern, flags)
    except re.error:
        # Let re.compile raise the standard re.error with exact diagnostics.
        return False
    except RecursionError:
        return True
    try:
        _analyze_seq(parsed, parsed.state.flags, (), (), [0.0, 0.0], 0)
    except (_ReDoSHazard, RecursionError):
        return True
    return False


def _compile_safe_pattern(
    pattern: str | re.Pattern[str], flags: int = 0
) -> re.Pattern[str]:
    if isinstance(pattern, re.Pattern):
        if flags:
            raise ValueError("flags cannot be set when pattern is already compiled")
        source = pattern.pattern
        if not isinstance(source, str):
            raise TypeError("Regex pattern must be a string pattern, not bytes")
        if not source:
            raise ValueError("Regex pattern must be nonempty")
        if _has_redos_hazard(source, pattern.flags):
            raise ValueError(
                "Regex pattern exceeds length limit or contains nested/unsafe quantifiers"
            )
        return pattern
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("Regex pattern must be a nonempty string or compiled Pattern")
    if not isinstance(flags, int) or isinstance(flags, bool):
        raise TypeError("flags must be an int")
    if _has_redos_hazard(pattern, flags):
        raise ValueError(
            "Regex pattern exceeds length limit or contains nested/unsafe quantifiers"
        )
    try:
        return re.compile(pattern, flags)
    except re.error as error:
        raise ValueError(f"Invalid regex pattern: {error}") from None


class GlossaryMatcher:
    """Pure-Python Aho-Corasick glossary matcher producing typed Match spans.

    Implements the Detector protocol so it can be passed via ``detector=`` or
    ``Policy(detectors=(...))`` without installing optional C extensions.
    """

    def __init__(
        self,
        terms: Mapping[str, Iterable[str]] | Iterable[str | tuple[str, str]],
        *,
        kind: str = "GLOSSARY",
        case_sensitive: bool = False,
        word_boundaries: bool = True,
        korean_particles: bool = True,
        priority: Collection[str] | None = None,
    ) -> None:
        default_kind = _validate_kind(kind, "kind")
        if type(case_sensitive) is not bool:
            raise TypeError("case_sensitive must be a boolean")
        if type(word_boundaries) is not bool:
            raise TypeError("word_boundaries must be a boolean")
        if type(korean_particles) is not bool:
            raise TypeError("korean_particles must be a boolean")

        priority_rank: dict[str, int] = {}
        if priority is not None:
            if isinstance(priority, (str, bytes)) or not isinstance(priority, Collection):
                raise TypeError("priority must be a collection of kind names")
            for idx, name in enumerate(dict.fromkeys(priority)):
                priority_rank[_validate_kind(name, "priority")] = idx

        pairs: list[tuple[str, str]] = []
        if isinstance(terms, Mapping):
            for entry_kind, values in terms.items():
                valid_kind = _validate_kind(entry_kind, "glossary kind")
                if isinstance(values, (str, bytes)):
                    raise TypeError("Glossary values must be an iterable of strings")
                for term in values:
                    if not isinstance(term, str) or not term:
                        raise ValueError("Glossary terms must be nonempty strings")
                    pairs.append((term, valid_kind))
        elif isinstance(terms, (str, bytes)):
            raise TypeError("terms must be a mapping or iterable of nonempty strings")
        else:
            for item in terms:
                if isinstance(item, str):
                    if not item:
                        raise ValueError("Glossary terms must be nonempty strings")
                    pairs.append((item, default_kind))
                elif (
                    isinstance(item, tuple)
                    and len(item) == 2
                    and isinstance(item[0], str)
                    and item[0]
                ):
                    pairs.append((item[0], _validate_kind(item[1], "glossary kind")))
                else:
                    raise ValueError(
                        "Glossary entries must be nonempty strings or (term, kind) pairs"
                    )

        self._case_sensitive = case_sensitive
        self._word_boundaries = word_boundaries
        self._korean_particles = korean_particles
        self._term_count = len(pairs)

        seen_kinds: dict[str, int] = dict(priority_rank)
        next_rank = len(seen_kinds)
        for _, entry_kind in pairs:
            if entry_kind not in seen_kinds:
                seen_kinds[entry_kind] = next_rank
                next_rank += 1
        self._kind_rank = seen_kinds

        self._edges: list[dict[str, int]] = [{}]
        # state -> (length_in_key_chars, kind, kind_rank)
        self._end: dict[int, tuple[int, str, int]] = {}
        for raw_term, entry_kind in pairs:
            key = raw_term if case_sensitive else raw_term.casefold()
            if not key:
                continue
            rank = seen_kinds[entry_kind]
            state = 0
            for ch in key:
                nxt = self._edges[state].get(ch)
                if nxt is None:
                    nxt = len(self._edges)
                    self._edges[state][ch] = nxt
                    self._edges.append({})
                state = nxt
            existing = self._end.get(state)
            if existing is None or rank < existing[2]:
                self._end[state] = (len(key), entry_kind, rank)

        self._fail = [0] * len(self._edges)
        self._output = [0] * len(self._edges)
        queue = deque(self._edges[0].values())
        while queue:
            parent = queue.popleft()
            for ch, child in self._edges[parent].items():
                link = self._advance(self._fail[parent], ch)
                self._fail[child] = link
                self._output[child] = link if link in self._end else self._output[link]
                queue.append(child)

    def _advance(self, state: int, ch: str) -> int:
        while state and ch not in self._edges[state]:
            state = self._fail[state]
        return self._edges[state].get(ch, 0)

    def __call__(self, text: str) -> list:
        from ._detection import Match

        if not isinstance(text, str):
            raise TypeError("text must be a string")
        if not self._end or not text:
            return []

        if self._case_sensitive:
            view = text
            starts: list[int] | range = range(len(text))
            ends: list[int] | range = starts
        else:
            view, starts, ends = _casefold_view(text)

        raw_hits: list[tuple[int, int, int, str]] = []
        state = 0
        view_len = len(view)
        for end, ch in enumerate(view, 1):
            state = self._advance(state, ch)
            hit = state if state in self._end else self._output[state]
            while hit:
                length, kind, rank = self._end[hit]
                hit = self._output[hit]
                start = end - length
                if not isinstance(starts, range):
                    if (start and starts[start] == ends[start - 1]) or (
                        end < view_len and ends[end - 1] == starts[end]
                    ):
                        continue
                if self._word_boundaries:
                    if start and _is_word_char(view[start - 1]) and _is_word_char(view[start]):
                        continue
                    if end < view_len and _is_word_char(view[end - 1]) and _is_word_char(view[end]):
                        if self._korean_particles and "가" <= view[end] <= "힣":
                            suffix = _KOREAN_PARTICLE.match(view, end)
                            suffix_end = suffix.end() if suffix is not None else end
                            if suffix_end == end or (
                                suffix_end < view_len and _is_word_char(view[suffix_end])
                            ):
                                continue
                        else:
                            continue
                src_start = start if isinstance(starts, range) else starts[start]
                src_end = end if isinstance(ends, range) else ends[end - 1] + 1
                raw_hits.append((src_start, src_end, rank, kind))

        if not raw_hits:
            return []
        raw_hits.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2]))
        matches: list[Match] = []
        last_end = -1
        for src_start, src_end, _, kind in raw_hits:
            if src_start < last_end:
                continue
            matches.append(Match(src_start, src_end, kind))
            last_end = src_end
        return matches

    def __repr__(self) -> str:
        return (
            f"GlossaryMatcher(terms={self._term_count}, "
            f"case_sensitive={self._case_sensitive!r}, "
            f"word_boundaries={self._word_boundaries!r})"
        )


@dataclass(frozen=True, slots=True)
class RegexRule:
    """One declarative regular-expression rule with ReDoS screening."""

    kind: str
    pattern: str | re.Pattern[str] = field(repr=False)
    group: int | str = field(default=0, kw_only=True)
    flags: int = field(default=0, kw_only=True)
    name: str = field(default="", kw_only=True)
    _compiled: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _validate_kind(self.kind, "kind")
        if type(self.name) is not str:
            raise TypeError("name must be a string")
        compiled = _compile_safe_pattern(self.pattern, self.flags)
        if type(self.group) is int:
            if not 0 <= self.group <= compiled.groups:
                raise ValueError("RegexRule group index is out of range")
        elif type(self.group) is str:
            if self.group not in compiled.groupindex:
                raise ValueError("RegexRule named group does not exist in pattern")
        else:
            raise TypeError("group must be an int or str")
        object.__setattr__(self, "_compiled", compiled)


class RegexMatcher:
    """Run an ordered collection of declarative RegexRule entries as a Detector."""

    def __init__(self, rules: Iterable[RegexRule]) -> None:
        if isinstance(rules, (str, bytes)):
            raise TypeError("rules must be an iterable of RegexRule")
        collected = tuple(rules)
        if not all(isinstance(rule, RegexRule) for rule in collected):
            raise TypeError("rules must contain only RegexRule instances")
        self._rules = collected

    @property
    def rules(self) -> tuple[RegexRule, ...]:
        return self._rules

    def __call__(self, text: str) -> list:
        from ._detection import Match

        if not isinstance(text, str):
            raise TypeError("text must be a string")
        if not self._rules or not text:
            return []
        found: list[Match] = []
        for rule in self._rules:
            group = rule.group
            kind = rule.kind
            for hit in rule._compiled.finditer(text):
                start, end = hit.span(group)
                if 0 <= start < end <= len(text):
                    found.append(Match(start, end, kind))
        return found

    def __repr__(self) -> str:
        return f"RegexMatcher(rules={len(self._rules)})"


class Allowlist:
    """Exclude exact matched values or full-matched regex patterns from detection."""

    def __init__(
        self,
        terms: Iterable[str] = (),
        *,
        patterns: Iterable[str | re.Pattern[str]] = (),
        kinds: Collection[str] | None = None,
        case_sensitive: bool = False,
    ) -> None:
        if isinstance(terms, (str, bytes)):
            raise TypeError("terms must be an iterable of strings")
        if isinstance(patterns, (str, bytes)):
            raise TypeError("patterns must be an iterable of regex patterns")
        if type(case_sensitive) is not bool:
            raise TypeError("case_sensitive must be a boolean")

        validated_terms: set[str] = set()
        for term in terms:
            if not isinstance(term, str) or not term:
                raise ValueError("Allowlist terms must be nonempty strings")
            validated_terms.add(term if case_sensitive else term.casefold())

        compiled_patterns: list[re.Pattern[str]] = []
        for pat in patterns:
            flags = 0 if case_sensitive or isinstance(pat, re.Pattern) else re.IGNORECASE
            compiled_patterns.append(_compile_safe_pattern(pat, flags))

        validated_kinds: frozenset[str] | None = None
        if kinds is not None:
            if isinstance(kinds, (str, bytes)) or not isinstance(kinds, Collection):
                raise TypeError("kinds must be a collection of kind names")
            validated_kinds = frozenset(_validate_kind(k, "kinds") for k in kinds)

        self._terms = frozenset(validated_terms)
        self._patterns = tuple(compiled_patterns)
        self._kinds = validated_kinds
        self._case_sensitive = case_sensitive

    @property
    def kinds(self) -> frozenset[str] | None:
        return self._kinds

    def allows(self, value: str, kind: str) -> bool:
        if self._kinds is not None and kind not in self._kinds:
            return False
        probe = value if self._case_sensitive else value.casefold()
        if probe in self._terms:
            return True
        return any(pattern.fullmatch(value) is not None for pattern in self._patterns)

    def __repr__(self) -> str:
        return (
            f"Allowlist(terms={len(self._terms)}, patterns={len(self._patterns)}, "
            f"case_sensitive={self._case_sensitive!r})"
        )
