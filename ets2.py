"""
Read an ETS2 / ATS save game and report on it.

A save is a `.sii` unit file like any other -- `sii.decode()` gets it down to
binary `BSII`, and this module reads the units that matter out of it.  Right
now that is the delivery log: every job the profile has finished, with its
source and destination company, cargo, distance, revenue, truck and job type.

The delivery log entry stores those in one `params` string array whose slots
are positional and undocumented; the indices below come from the community's
reverse engineering (forum.scssoft.com, topic 317674) and match the reference
implementation.  They are the one part of this module that is guesswork rather
than format specification -- `--json` output is the safest thing to build on.

Cargo metadata (weight class, trailer body types, ADR class) is read from the
installed game rather than baked in, so it reflects whatever DLC the profile
actually owns.  See `cargo_metadata()`.
"""

import collections
import os
import re

import sii

__all__ = ["SaveError", "Delivery", "Save", "load", "cargo_metadata",
           "CargoInfo", "format_report"]

COMPANY_PREFIX = "company.volatile."
CARGO_PREFIX = "cargo."
VEHICLE_PREFIX = "vehicle."

# Positions inside `delivery_log_entry.params`.
P_SOURCE_COMPANY = 1
P_DESTINATION_COMPANY = 2
P_CARGO = 3
P_REVENUE = 5
P_DISTANCE = 6
P_TRUCK = 16
P_JOB_TYPE = 18
MIN_PARAMS = P_JOB_TYPE + 1


class SaveError(Exception):
    """A decoded file that does not look like a save game."""


class Delivery:
    """One finished job."""

    __slots__ = ("source_company", "destination_company", "cargo",
                 "distance_km", "revenue", "truck", "job_type")

    def __init__(self, source_company, destination_company, cargo,
                 distance_km, revenue, truck, job_type):
        self.source_company = source_company
        self.destination_company = destination_company
        self.cargo = cargo
        self.distance_km = distance_km
        self.revenue = revenue
        self.truck = truck
        self.job_type = job_type

    @classmethod
    def from_params(cls, params):
        """Build from a `params` array, or return None if it is too short or
        the numeric slots do not parse -- a malformed entry should not sink
        the whole log."""
        if len(params) < MIN_PARAMS:
            return None
        text = [p.decode("utf-8", "replace") if isinstance(p, bytes) else p
                for p in params]
        try:
            distance = int(text[P_DISTANCE])
            revenue = float(text[P_REVENUE])
        except ValueError:
            return None
        return cls(text[P_SOURCE_COMPANY], text[P_DESTINATION_COMPANY],
                   text[P_CARGO], distance, revenue, text[P_TRUCK],
                   text[P_JOB_TYPE])

    @property
    def cargo_id(self):
        return strip_prefix(self.cargo, CARGO_PREFIX)

    @property
    def source_id(self):
        return company_id(self.source_company)

    @property
    def destination_id(self):
        return company_id(self.destination_company)

    @property
    def brand(self):
        return strip_prefix(self.truck, VEHICLE_PREFIX).split(".")[0]

    def __repr__(self):
        return (f"Delivery({self.cargo_id} {self.source_id}->"
                f"{self.destination_id}, {self.distance_km} km, "
                f"{self.revenue:.0f})")

    def as_dict(self):
        return {"source_company": self.source_id,
                "destination_company": self.destination_id,
                "cargo": self.cargo_id, "distance_km": self.distance_km,
                "revenue": self.revenue, "truck": self.truck,
                "brand": self.brand, "job_type": self.job_type}


def strip_prefix(value, prefix):
    return value[len(prefix):] if value.startswith(prefix) else value


def company_id(value):
    """`company.volatile.stokes.amsterdam` -> `stokes`."""
    return strip_prefix(value, COMPANY_PREFIX).split(".")[0]


def _top(counts, n=10):
    """The `n` most frequent keys, ties broken by name.

    `Counter.most_common` breaks ties by insertion order, which here means the
    order deliveries happen to appear in the log -- so two runs over different
    saves with the same totals would rank differently.  Sorting the tie makes
    the output depend only on the data.
    """
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n]


class Save:
    """The parts of a save game this module understands."""

    def __init__(self, bsii_file, deliveries):
        self.bsii = bsii_file
        self.deliveries = deliveries

    def __repr__(self):
        return f"Save({len(self.deliveries)} deliveries)"

    def analytics(self, cargo_meta=None):
        """Aggregate the delivery log.  `cargo_meta` is an optional mapping
        from `cargo_metadata()`, which adds the trailer/ADR breakdowns."""
        d = self.deliveries
        jobs = collections.Counter(x.job_type for x in d)
        brand_km = collections.Counter()
        company_jobs = collections.Counter()
        cargo_jobs = collections.Counter()
        for x in d:
            brand_km[x.brand] += x.distance_km
            company_jobs[x.source_id] += 1
            company_jobs[x.destination_id] += 1
            cargo_jobs[x.cargo_id] += 1

        total_km = sum(x.distance_km for x in d)
        total_rev = sum(x.revenue for x in d)
        out = {
            "delivery_count": len(d),
            "total_distance_km": total_km,
            "total_revenue": total_rev,
            "revenue_per_km": (total_rev / total_km) if total_km else 0.0,
            "average_distance_km": (total_km / len(d)) if d else 0.0,
            "unique_cargos": sorted(cargo_jobs),
            "unique_companies": sorted(company_jobs),
            "job_type_breakdown": dict(sorted(jobs.items())),
            "brand_distance_km": dict(sorted(brand_km.items())),
            "top_cargos": _top(cargo_jobs),
            "top_companies": _top(company_jobs),
        }
        if cargo_meta:
            body = collections.Counter()
            groups = collections.Counter()
            adr = collections.Counter()
            known = 0
            for x in d:
                info = cargo_meta.get(x.cargo_id)
                if info is None:
                    continue
                known += 1
                for b in info.body_types:
                    body[b] += 1
                for g in info.groups:
                    groups[g] += 1
                adr[info.adr_class or 0] += 1
            out["cargo_metadata_hits"] = known
            out["trailer_body_types"] = dict(sorted(body.items()))
            out["cargo_groups"] = dict(sorted(groups.items()))
            out["adr_classes"] = dict(sorted(adr.items()))
            out["cargo_coverage"] = {
                "hauled": len(out["unique_cargos"]),
                "available": len(cargo_meta),
            }
        return out


def load(data):
    """Decode `data` (any SII encoding) and pull the save out of it."""
    binary = sii.decode(data, keep_binary=True)
    if sii.detect(binary) != sii.BSII:
        raise SaveError(
            "save games are stored as binary SII; this file decoded to "
            f"{sii.detect(binary)}, which carries no structure to read")
    import bsii
    parsed = bsii.parse(binary)
    return Save(parsed, _deliveries(parsed))


def _deliveries(parsed):
    """Delivery log entries, in the order the log lists them."""
    log = next(parsed.blocks_named("delivery_log"), None)
    if log is None:
        raise SaveError("no delivery_log unit in this file -- is it a save?")
    proto = parsed.prototypes[log.prototype_id]
    idx = proto.field_index("entries")
    if idx is None:
        raise SaveError("delivery_log has no 'entries' field")
    order = log.values[idx]
    if not isinstance(order, list):
        raise SaveError("delivery_log 'entries' is not an array of IDs")

    by_id = {}
    entry_proto = None
    for block in parsed.blocks_named("delivery_log_entry"):
        by_id[block.id] = block
        entry_proto = entry_proto or parsed.prototypes[block.prototype_id]
    if entry_proto is None:
        return []
    pidx = entry_proto.field_index("params")
    if pidx is None:
        raise SaveError("delivery_log_entry has no 'params' field")

    out = []
    for entry_id in order:
        block = by_id.get(entry_id)
        if block is None:
            continue
        entry = Delivery.from_params(block.values[pidx])
        if entry is not None:
            out.append(entry)
    return out


# --------------------------------------------------------------------------
# Cargo metadata, read from the installed game
# --------------------------------------------------------------------------

class CargoInfo:
    """What the game's own `cargo_data` unit says about one cargo."""

    __slots__ = ("id", "name", "groups", "body_types", "mass", "volume",
                 "adr_class", "reward_per_km")

    def __init__(self, id, name="", groups=(), body_types=(), mass=None,
                 volume=None, adr_class=None, reward_per_km=None):
        self.id = id
        self.name = name
        self.groups = tuple(groups)
        self.body_types = tuple(body_types)
        self.mass = mass
        self.volume = volume
        self.adr_class = adr_class
        self.reward_per_km = reward_per_km

    def __repr__(self):
        return f"CargoInfo({self.id!r}, body_types={self.body_types})"


_UNIT = re.compile(r"^\s*cargo_data\s*:\s*(\S+)")
_ATTR = re.compile(r"^\s*(\w+)\s*(\[\s*\d*\s*\])?\s*:\s*(.*?)\s*$")


def parse_cargo_units(text):
    """Pull `cargo_data` units out of textual SII."""
    out = {}
    current = None
    fields = None
    for line in text.splitlines():
        line = line.split("#", 1)[0].split("//", 1)[0]
        unit = _UNIT.match(line)
        if unit:
            current = strip_prefix(unit.group(1), CARGO_PREFIX)
            fields = collections.defaultdict(list)
            continue
        if current is None:
            continue
        if line.strip().startswith("}"):
            out[current] = _cargo_from_fields(current, fields)
            current = None
            continue
        attr = _ATTR.match(line)
        if attr and attr.group(1) not in ("cargo_data",):
            fields[attr.group(1)].append(attr.group(3).strip('"'))
    if current is not None:
        out[current] = _cargo_from_fields(current, fields)
    return out


def _num(fields, key, cast):
    try:
        return cast(fields[key][0])
    except (KeyError, IndexError, ValueError):
        return None


def _cargo_from_fields(cid, fields):
    return CargoInfo(
        cid,
        name=fields.get("name", [""])[0],
        groups=fields.get("group", ()),
        body_types=fields.get("body_types", ()),
        mass=_num(fields, "mass", float),
        volume=_num(fields, "volume", float),
        adr_class=_num(fields, "adr_class", int),
        reward_per_km=_num(fields, "unit_reward_per_km", float),
    )


def cargo_metadata(game_dir, quiet=True):
    """Read every `def/cargo/*` unit out of the archives in `game_dir`.

    Later archives win, matching how the game mounts them, so DLC definitions
    override base ones.  Returns `{cargo_id: CargoInfo}`.
    """
    import glob
    from archive import open_archive

    out = {}
    for path in sorted(glob.glob(os.path.join(game_dir, "*.scs"))):
        if os.path.getsize(path) == 0:
            continue
        try:
            with open_archive(path) as a:
                a.build_tree()
                for e in a.entries.values():
                    name = getattr(e, "name", None)
                    if not name or not name.startswith("def/cargo"):
                        continue
                    if getattr(e, "is_dir", False):
                        continue
                    try:
                        raw = sii.decode(a.read_raw(e), errors="ignore")
                    except Exception:                            # noqa: BLE001
                        continue
                    out.update(parse_cargo_units(
                        raw.decode("utf-8", "replace")))
        except Exception as ex:                                  # noqa: BLE001
            if not quiet:
                print(f"  ! {os.path.basename(path)}: {ex}")
    return out


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------

def format_report(stats, width=64):
    """A readable summary of `Save.analytics()`."""
    lines = []
    ap = lines.append
    ap("=" * width)
    ap("delivery log")
    ap("=" * width)
    ap(f"  deliveries        : {stats['delivery_count']:,}")
    ap(f"  total distance    : {stats['total_distance_km']:,} km")
    ap(f"  total revenue     : {stats['total_revenue']:,.0f}")
    if stats["delivery_count"]:
        ap(f"  average distance  : {stats['average_distance_km']:,.0f} km")
        ap(f"  revenue per km    : {stats['revenue_per_km']:,.2f}")
    ap(f"  distinct cargos   : {len(stats['unique_cargos']):,}")
    ap(f"  distinct companies: {len(stats['unique_companies']):,}")

    def table(title, pairs, fmt="{:,}"):
        if not pairs:
            return
        ap("")
        ap(f"  {title}")
        for k, v in pairs:
            ap(f"    {str(k):28} {fmt.format(v)}")

    table("job types", sorted(stats["job_type_breakdown"].items()))
    table("distance by brand (km)",
          sorted(stats["brand_distance_km"].items(), key=lambda kv: -kv[1]))
    table("most hauled cargo", stats["top_cargos"])
    table("busiest companies", stats["top_companies"])
    if "trailer_body_types" in stats:
        table("trailer body types",
              sorted(stats["trailer_body_types"].items(), key=lambda kv: -kv[1]))
        table("cargo groups",
              sorted(stats["cargo_groups"].items(), key=lambda kv: -kv[1]))
        adr = {k: v for k, v in stats["adr_classes"].items() if k}
        table("ADR classes", sorted(adr.items()))
        cov = stats["cargo_coverage"]
        ap("")
        pct = 100.0 * cov["hauled"] / cov["available"] if cov["available"] else 0
        ap(f"  cargo coverage    : {cov['hauled']:,} of {cov['available']:,} "
           f"defined in this installation ({pct:.1f}%)")
    return "\n".join(lines)
