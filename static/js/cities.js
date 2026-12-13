let dynamicCitiesCache = [];
let popularCitiesLoaded = false;
let preloadCitiesPromise = null;

function normalizeText(str) {
    if (!str) return "";
    return str
        .toString()
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .replace(/ț|Ț|ţ|Ţ/g, "t")
        .replace(/ș|Ș|ş|Ş/g, "s")
        .replace(/\s+/g, " ")
        .toLowerCase()
        .trim();
}

function compactText(str) {
    return normalizeText(str).replace(/[\s\-]+/g, "");
}

function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str).replace(/[&<>"']/g, function (ch) {
        return {
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            '"': "&quot;",
            "'": "&#39;"
        }[ch];
    });
}

function getCityAliasTokens(city) {
    const tokens = new Set();
    if (city.name) {
        tokens.add(normalizeText(city.name));
        tokens.add(compactText(city.name));
    }
    if (city.name_hu) {
        tokens.add(normalizeText(city.name_hu));
        tokens.add(compactText(city.name_hu));
    }
    if (city.aliases) {
        String(city.aliases)
            .split("|")
            .forEach((p) => {
                const n = normalizeText(p);
                if (n) {
                    tokens.add(n);
                    tokens.add(compactText(n));
                }
            });
    }
    return Array.from(tokens);
}

function isGenericSubtitle(sub) {
    const s = normalizeText(sub);
    return !s || s === "romania";
}

function areSameCityEntry(a, b) {
    const aName = normalizeText(a.name);
    const bName = normalizeText(b.name);
    const aSub = normalizeText(a.subtitle || "");
    const bSub = normalizeText(b.subtitle || "");

    const hasCoords =
        a.lat !== undefined && a.lat !== null &&
        a.lng !== undefined && a.lng !== null &&
        b.lat !== undefined && b.lat !== null &&
        b.lng !== undefined && b.lng !== null;

    const closeCoords = hasCoords
        ? Math.abs(Number(a.lat) - Number(b.lat)) <= 0.18 &&
          Math.abs(Number(a.lng) - Number(b.lng)) <= 0.18
        : true;

    // Pontos névegyezés ugyanabban a megyében vagy közel azonos koordinátával
    if (aName === bName && (aSub === bSub || isGenericSubtitle(aSub) || isGenericSubtitle(bSub)) && closeCoords) {
        return true;
    }

    // Magyar–román névpár vagy alias egyezés (pl. "Brassó" és "Brașov (Brassó)")
    const aTokens = getCityAliasTokens(a);
    const bTokens = getCityAliasTokens(b);
    const sharesToken = aTokens.some((t) => t.length >= 3 && bTokens.includes(t));

    if (sharesToken && (isGenericSubtitle(aSub) || isGenericSubtitle(bSub) || aSub === bSub) && closeCoords) {
        return true;
    }

    return false;
}

function combineTwoCityRecords(existing, incoming) {
    // Mindig a megyével és magyar névvel rendelkező kanonikus román rekord legyen az elsődleges
    const existingIsCanonical = !isGenericSubtitle(existing.subtitle) || Boolean(existing.name_hu);
    const incomingIsCanonical = !isGenericSubtitle(incoming.subtitle) || Boolean(incoming.name_hu);

    const primary = (!existingIsCanonical && incomingIsCanonical) ? incoming : existing;
    const secondary = primary === existing ? incoming : existing;

    const mergedAliasSet = new Set([
        ...getCityAliasTokens(primary),
        ...getCityAliasTokens(secondary)
    ]);

    return {
        ...secondary,
        ...primary,
        name: primary.name,
        name_hu: primary.name_hu || secondary.name_hu || (normalizeText(secondary.name) !== normalizeText(primary.name) ? secondary.name : null),
        subtitle: !isGenericSubtitle(primary.subtitle) ? primary.subtitle : (secondary.subtitle || "Románia"),
        importance: Math.max(primary.importance || 0, secondary.importance || 0),
        popularity: Math.max(primary.popularity || 0, secondary.popularity || 0),
        isPopular: Boolean(primary.isPopular || secondary.isPopular),
        aliases: "|" + Array.from(mergedAliasSet).join("|") + "|"
    };
}

function mergeCitiesIntoCache(items) {
    if (!Array.isArray(items)) return;
    items.forEach((item) => {
        if (!item || !item.name) return;
        const existingIdx = dynamicCitiesCache.findIndex((c) => areSameCityEntry(c, item));
        if (existingIdx >= 0) {
            dynamicCitiesCache[existingIdx] = combineTwoCityRecords(dynamicCitiesCache[existingIdx], item);
        } else {
            dynamicCitiesCache.push(item);
        }
    });
}

function deduplicateCityResults(items) {
    if (!Array.isArray(items)) return [];
    const deduped = [];
    items.forEach((item) => {
        if (!item || !item.name) return;
        const cachedMatch = dynamicCitiesCache.find((c) => areSameCityEntry(c, item));
        const normalizedItem = cachedMatch ? combineTwoCityRecords(cachedMatch, item) : item;

        const idx = deduped.findIndex((d) => areSameCityEntry(d, normalizedItem));
        if (idx >= 0) {
            deduped[idx] = combineTwoCityRecords(deduped[idx], normalizedItem);
        } else {
            deduped.push(normalizedItem);
        }
    });
    return deduped;
}

async function preloadPopularCities() {
    if (popularCitiesLoaded) return;
    if (preloadCitiesPromise) return preloadCitiesPromise;

    preloadCitiesPromise = (async () => {
        try {
            const res = await fetch("/api/cities?limit=500");
            if (!res.ok) return;
            const data = await res.json();
            mergeCitiesIntoCache(data);
            popularCitiesLoaded = true;
        } catch (_) {
        } finally {
            preloadCitiesPromise = null;
        }
    })();

    return preloadCitiesPromise;
}

function getTopUsedCities(limit = 6) {
    return [...dynamicCitiesCache]
        .sort(
            (a, b) =>
                ((b.popularity || 0) * 3 + (b.importance || 0)) - ((a.popularity || 0) * 3 + (a.importance || 0)) ||
                a.name.localeCompare(b.name, "hu")
        )
        .slice(0, limit);
}

function getRankedLocalCities(queryRaw) {
    const qNorm = normalizeText(queryRaw);
    const qComp = compactText(queryRaw);
    if (!qComp) return getTopUsedCities(6);

    const scored = [];
    for (const city of dynamicCitiesCache) {
        const cNorm = normalizeText(city.name);
        const cComp = compactText(city.name);
        const huNorm = normalizeText(city.name_hu);
        const huComp = compactText(city.name_hu);
        const aliases = getCityAliasTokens(city);

        let matchScore = 0;

        if (cNorm === qNorm || (huNorm && huNorm === qNorm) || cComp === qComp || (huComp && huComp === qComp)) {
            matchScore = 1000;
        } else if (aliases.includes(qNorm) || aliases.includes(qComp)) {
            matchScore = 960;
        } else if (
            cNorm.startsWith(qNorm) ||
            (huNorm && huNorm.startsWith(qNorm)) ||
            cComp.startsWith(qComp) ||
            (huComp && huComp.startsWith(qComp))
        ) {
            matchScore = 840;
        } else if (aliases.some((a) => a.startsWith(qNorm) || a.startsWith(qComp))) {
            matchScore = 800;
        } else if (
            cNorm.split(/[\s-]+/).some((w) => w.startsWith(qNorm)) ||
            (huNorm && huNorm.split(/[\s-]+/).some((w) => w.startsWith(qNorm)))
        ) {
            matchScore = 650;
        } else if (
            cNorm.includes(qNorm) ||
            cComp.includes(qComp) ||
            aliases.some((a) => a.includes(qNorm) || a.includes(qComp))
        ) {
            matchScore = 480;
        }

        if (matchScore > 0) {
            const impBonus = city.importance || 0;
            const popBonus = Math.min(city.popularity || 0, 20);
            scored.push({
                ...city,
                _score: matchScore + impBonus + popBonus
            });
        }
    }

    scored.sort((a, b) => b._score - a._score || a.name.localeCompare(b.name, "hu"));
    return scored.slice(0, 15).map(({ _score, ...rest }) => rest);
}

function hasExactLocalCityMatch(queryRaw) {
    const qNorm = normalizeText(queryRaw);
    const qComp = compactText(queryRaw);
    if (!qComp) return false;
    return dynamicCitiesCache.some((city) => {
        if ((city.importance || 0) <= 0) return false;
        const cNorm = normalizeText(city.name);
        const cComp = compactText(city.name);
        const huNorm = normalizeText(city.name_hu);
        const huComp = compactText(city.name_hu);
        const aliases = getCityAliasTokens(city);
        return (
            cNorm === qNorm ||
            (huNorm && huNorm === qNorm) ||
            cComp === qComp ||
            (huComp && huComp === qComp) ||
            aliases.includes(qNorm) ||
            aliases.includes(qComp) ||
            cNorm.startsWith(qNorm) ||
            (huNorm && huNorm.startsWith(qNorm)) ||
            cComp.startsWith(qComp) ||
            (huComp && huComp.startsWith(qComp))
        );
    });
}

async function fetchCitiesFromServer(queryRaw, signal) {
    const res = await fetch(`/api/cities?q=${encodeURIComponent(queryRaw)}&limit=15`, { signal });
    if (!res.ok) return [];
    const data = await res.json();
    mergeCitiesIntoCache(data);
    return deduplicateCityResults(data);
}

document.addEventListener("DOMContentLoaded", () => {
    preloadPopularCities();
});