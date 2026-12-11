"""Curated seed corpus for the Topic Hunter.

WHY THIS EXISTS
    The Hunter needs ~50 candidate topics per cycle. Live sources supply a
    handful (Reddit/RSS, optional YouTube key); the rest start from HERE — a
    curated list of historical subject AREAS, each tagged with a region,
    period, coverage level (how much documentary/internet coverage the area
    tends to attract) and a short mystery framing.

WHAT THIS IS NOT
    These are directions to research, not facts. Nothing here asserts that an
    event happened, that a mystery is real, or that a source exists. Every
    eventual claim must come from research with a citable source, or it stays
    UNKNOWN (see the evidence ledger rules).

Each seed is (subject, framing, region, period, coverage), where coverage is
an estimate on a 0..1 scale used only by the Competition-gap sub-score:
    0.0 = barely covered anywhere; 0.5 = some articles/videos; 0.8 = saturated.
Estimates are editorial, are labelled as such in every topic card, and are
never presented as measured statistics.
"""

from __future__ import annotations

# (subject, framing, region, period, coverage)
SEEDS: tuple[tuple[str, str, str, str, float], ...] = (
    # --- underwater / coastal
    ("the sunken harbour of Thonis-Heracleion", "a city swallowed by the sea",
     "Egypt", "ancient", 0.45),
    ("the Bronze Age shipwreck at Uluburun", "a cargo no one can fully explain",
     "Turkey", "ancient", 0.40),
    ("the drowned villages of the Black Sea coast", "settlements lost to the water",
     "Eastern Europe", "medieval", 0.15),
    ("the sunken fleet of Scapa Flow", "warships scuttled on purpose",
     "Scotland", "20th century", 0.55),
    ("the lost harbour of Rome at Ostia", "a port that silted out of history",
     "Italy", "ancient", 0.35),
    # --- abandoned settlements
    ("the abandoned island of Hashima", "a city emptied almost overnight",
     "Japan", "20th century", 0.65),
    ("the vanished settlement of Roanoke", "a colony that left one word behind",
     "North America", "early modern", 0.70),
    ("the abandoned Forbidden City of the Khmer", "a capital swallowed by jungle",
     "Cambodia", "medieval", 0.35),
    ("the empty villages of the Hebrides", "communities cleared by policy",
     "Scotland", "modern", 0.25),
    ("the abandoned mining town of Kolmanskop", "a town buried by sand",
     "Namibia", "20th century", 0.55),
    ("the lost city of the Maya at Tikal", "a metropolis hidden by forest",
     "Guatemala", "ancient", 0.60),
    ("the abandoned Antarctic bases of the heroic age", "huts frozen in time",
     "Antarctica", "20th century", 0.20),
    # --- catastrophes
    ("the eruption that buried Pompeii and Herculaneum", "a city frozen mid-life",
     "Italy", "ancient", 0.85),
    ("the volcanic destruction of Akrotiri on Santorini", "a town preserved in ash",
     "Greece", "ancient", 0.40),
    ("the earthquake that levelled Lisbon in 1755", "a capital destroyed on a holy day",
     "Portugal", "early modern", 0.45),
    ("the collapse of the Bronze Age trade networks", "a civilisation-wide blackout",
     "Mediterranean", "ancient", 0.30),
    ("the summer without a sun after Tambora", "a year the weather failed",
     "Indonesia", "modern", 0.35),
    # --- lost knowledge
    ("the library of Alexandria and what actually burned", "the most famous lost library",
     "Egypt", "ancient", 0.80),
    ("the Baghdad House of Wisdom", "a library at the centre of the world",
     "Iraq", "medieval", 0.35),
    ("the Antikythera mechanism", "a machine centuries ahead of its time",
     "Greece", "ancient", 0.75),
    ("the Voynich manuscript", "a book nobody can read",
     "Europe", "medieval", 0.80),
    ("the missing maps of the Vinland voyages", "a coastline drawn before its time",
     "North Atlantic", "medieval", 0.20),
    # --- migration / exploration
    ("the Greenland Norse settlements", "a colony that faded without a battle",
     "Greenland", "medieval", 0.55),
    ("the desert caravanserais of the Silk Road", "rest stops lost to the dunes",
     "Central Asia", "medieval", 0.15),
    ("the Polynesian voyages across the Pacific", "navigation without instruments",
     "Pacific", "prehistory", 0.35),
    ("the trans-Saharan gold roads of Mali", "wealth that left few monuments",
     "West Africa", "medieval", 0.20),
    ("the disappeared colony of the Faroe Islands", "settlers who were never found",
     "North Atlantic", "medieval", 0.10),
    # --- conflict
    ("the battlefield that vanished under a reservoir", "a battle site no one can visit",
     "Europe", "19th century", 0.15),
    ("the lost legions of Rome at Teutoburg", "three legions that marched into legend",
     "Germany", "ancient", 0.60),
    ("the abandoned fortresses of the Sahara", "walls in the middle of nothing",
     "North Africa", "early modern", 0.10),
    ("the underground cities of Cappadocia", "cities built to be invisible",
     "Turkey", "ancient", 0.45),
    # --- science & technology
    ("the forgotten observatories of the 1800s", "science outposts left to decay",
     "Global", "19th century", 0.10),
    ("the first submarines and the crews who vanished", "a machine that promised"
     " secrecy", "Global", "19th century", 0.20),
    ("the abandoned radio stations of the Cold War", "voices still in the air",
     "Global", "20th century", 0.25),
    ("the lost engineering of Roman concrete", "a recipe that outlived its makers",
     "Mediterranean", "ancient", 0.50),
    ("the photographic plates of early expeditions", "images nobody catalogued",
     "Global", "19th century", 0.10),
    # --- single events with open questions
    ("the disappearance of the Franklin expedition", "two ships, no survivors",
     "Arctic", "19th century", 0.70),
    ("the mystery of the Mary Celeste", "a ship found sailing empty",
     "Atlantic", "19th century", 0.65),
    ("the disappearance of the Roanoke supplies", "a supply run that found nothing",
     "North America", "early modern", 0.35),
    ("the lost colony of the Amazon", "a settlement that may have been real",
     "South America", "early modern", 0.20),
    ("the fate of the Princes in the Tower", "heirs who vanished from the record",
     "England", "medieval", 0.85),
    # --- archaeology methods (coverage gaps)
    ("what satellite imaging revealed under the Sahara", "history seen from orbit",
     "Africa", "archaeology", 0.25),
    ("the ground-penetrating radar of buried cities", "reading the ground without digging",
     "Global", "archaeology", 0.15),
    ("the DNA that rewrote early European migrations", "genes as documents",
     "Europe", "prehistory", 0.30),
    ("the isotope clues in ancient teeth", "where people grew up, told by their bones",
     "Global", "archaeology", 0.10),
    ("the dendrochronology of lost ships", "tree rings as timestamps",
     "Global", "archaeology", 0.05),
    # --- ordinary life / little-told history
    ("the lives of the workers who built the pyramids", "the people behind the monuments",
     "Egypt", "ancient", 0.40),
    ("the vanished market towns of medieval England", "economic history with no ruins",
     "England", "medieval", 0.05),
    ("the women recorded in medieval guild registers", "names in the margins",
     "Europe", "medieval", 0.08),
    ("the everyday objects found in Roman sewers", "garbage as a historical record",
     "Mediterranean", "ancient", 0.12),
    ("the enslaved people named in shipping manifests", "documents that outlast silence",
     "Atlantic", "early modern", 0.15),
)

FRAMINGS = tuple(seed[1] for seed in SEEDS)
SUBJECTS = tuple(seed[0] for seed in SEEDS)


def seed_count() -> int:
    return len(SEEDS)


def rotate(offset: int = 0) -> tuple[tuple[str, str, str, str, float], ...]:
    """Seeds in a stable rotated order, so repeat cycles propose fresh topics."""
    if not SEEDS:
        return ()
    offset = offset % len(SEEDS)
    return SEEDS[offset:] + SEEDS[:offset]
