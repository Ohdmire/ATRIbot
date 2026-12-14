import rosu_pp_py as rosu

from ATRIlib.TOOLS.Download import fetch_beatmap_file_async_one

from ATRIlib.Config import path_config

beatmaps_path = path_config.beatmaps_path
beatmaps_path_tmp = path_config.beatmaps_path_tmp


def _build_map_attrs(beatmap, mods=None):
    builder = rosu.BeatmapAttributesBuilder(map=beatmap)
    if mods:
        builder.set_mods(mods)
        if isinstance(mods, list):
            for mod in mods:
                if isinstance(mod, dict) and mod.get("acronym") == "DA":
                    settings = mod.get("settings") or {}
                    if "approach_rate" in settings:
                        builder.set_ar(settings["approach_rate"], False)
                    if "circle_size" in settings:
                        builder.set_cs(settings["circle_size"], False)
                    if "overall_difficulty" in settings:
                        builder.set_od(settings["overall_difficulty"], False)
                    if "drain_rate" in settings:
                        builder.set_hp(settings["drain_rate"], False)
    built = builder.build()
    return {
        "cs": built.cs,
        "ar": built.ar,
        "od": built.od,
        "hp": built.hp,
        "clock_rate": built.clock_rate,
    }


def _has_classic_mod(mods):
    if isinstance(mods, list):
        return any(
            (isinstance(mod, dict) and mod.get("acronym") == "CL")
            or (isinstance(mod, str) and mod.upper() == "CL")
            for mod in mods
        )
    if isinstance(mods, str):
        return "CL" in mods.upper()
    return False


def is_lazer_score(data):
    """Determine whether an osu! API v2 score was played on osu!lazer."""
    if (data.get("build_id") or 0) > 0:
        return True
    if data.get("legacy_score_id") is not None:
        return False
    if (data.get("legacy_total_score") or 0) > 0:
        return False
    return not _has_classic_mod(data.get("mods"))


# 计算单条成绩的当前pp与if_fc pp（供choke等批量场景使用，仅计算一次难度）
async def calculate_if_fc_pp(
    beatmap_id,
    mods,
    acc,
    combo=None,
    statistics=None,
    Temp=False,
    lazer=None,
):
    await fetch_beatmap_file_async_one(beatmap_id, Temp=Temp)

    if Temp:
        file_path = beatmaps_path_tmp / f'{beatmap_id}.osu'
    else:
        file_path = beatmaps_path / f'{beatmap_id}.osu'

    if not file_path.exists() or file_path.stat().st_size == 0:
        raise FileNotFoundError(f"Beatmap file missing or empty: {file_path}")

    beatmap = rosu.Beatmap(path=str(file_path))

    if lazer is None:
        lazer = not _has_classic_mod(mods)

    diff_attrs = rosu.Difficulty(mods=mods, lazer=lazer).calculate(beatmap)

    stats = statistics or {}
    great = stats.get("great") or 0
    ok = stats.get("ok") or 0
    meh = stats.get("meh") or 0
    miss = stats.get("miss") or 0
    total_judged = great + ok + meh + miss
    map_total_objects = (
        (diff_attrs.n_circles or 0)
        + (diff_attrs.n_sliders or 0)
        + (diff_attrs.n_spinners or 0)
    )
    has_complete_stats = statistics is not None and total_judged == map_total_objects and total_judged > 0

    # 计算 if FC PP（将 miss 转为 300，满 combo）
    fc_perf = rosu.Performance(mods=mods, lazer=lazer)
    fc_perf.set_combo(None)
    fc_perf.set_misses(0)
    if has_complete_stats:
        fc_perf.set_n300(great + miss)
        fc_perf.set_n100(ok)
        fc_perf.set_n50(meh)
    else:
        fc_perf.set_accuracy(acc)
    fc_attrs = fc_perf.calculate(diff_attrs)

    # 计算当前成绩在相同算法下的实际 PP
    actual_perf = rosu.Performance(mods=mods, lazer=lazer)
    actual_perf.set_combo(combo)
    if has_complete_stats:
        actual_perf.set_n300(great)
        actual_perf.set_n100(ok)
        actual_perf.set_n50(meh)
        actual_perf.set_misses(miss)
        if lazer:
            if "large_tick_hit" in stats and stats["large_tick_hit"] is not None:
                actual_perf.set_large_tick_hits(stats["large_tick_hit"])
            if "slider_tail_hit" in stats and stats["slider_tail_hit"] is not None:
                actual_perf.set_slider_end_hits(stats["slider_tail_hit"])
    else:
        actual_perf.set_accuracy(acc)
        if statistics is not None:
            actual_perf.set_misses(miss)
    actual_attrs = actual_perf.calculate(diff_attrs)

    return {
        "pp": actual_attrs.pp,
        "fcpp": fc_attrs.pp,
        "maxcombo": diff_attrs.max_combo,
        "stars": diff_attrs.stars,
    }


# 计算pp(ranked or unranked)
async def calculate_pp_if_all(
    beatmap_id,
    mods,
    acc,
    combo,
    Temp=True,
    statistics=None,
    passed_objects=None,
    lazer=None,
):

    result = {}

    await fetch_beatmap_file_async_one(beatmap_id, Temp=Temp)

    if Temp:
        file_path = beatmaps_path_tmp / f'{beatmap_id}.osu'
    else:
        file_path = beatmaps_path / f'{beatmap_id}.osu'

    if not file_path.exists() or file_path.stat().st_size == 0:
        raise FileNotFoundError(f"Beatmap file missing or empty: {file_path}")

    beatmap = rosu.Beatmap(path=str(file_path))

    if lazer is None:
        lazer = not _has_classic_mod(mods)

    diff_attrs = rosu.Difficulty(mods=mods, lazer=lazer).calculate(beatmap)

    stats = statistics or {}
    great = stats.get("great") or 0
    ok = stats.get("ok") or 0
    meh = stats.get("meh") or 0
    miss = stats.get("miss") or 0
    total_judged = great + ok + meh + miss
    map_total_objects = (
        (diff_attrs.n_circles or 0)
        + (diff_attrs.n_sliders or 0)
        + (diff_attrs.n_spinners or 0)
    )
    has_complete_stats = (
        statistics is not None and total_judged == map_total_objects and total_judged > 0
    )

    perf = rosu.Performance(mods=mods, lazer=lazer)

    perf.set_combo(None)
    perf.set_misses(0)
    if has_complete_stats:
        perf.set_n300(great + miss)
        perf.set_n100(ok)
        perf.set_n50(meh)
    else:
        perf.set_accuracy(acc)
    attrs = perf.calculate(diff_attrs)
    result['fcpp'] = attrs.pp

    perf.set_n300(None)
    perf.set_n100(None)
    perf.set_n50(None)

    perf.set_accuracy(95)
    attrs = perf.calculate(diff_attrs)
    result['95fcpp'] = attrs.pp

    perf.set_accuracy(96)
    attrs = perf.calculate(diff_attrs)
    result['96fcpp'] = attrs.pp

    perf.set_accuracy(97)
    attrs = perf.calculate(diff_attrs)
    result['97fcpp'] = attrs.pp

    perf.set_accuracy(98)
    attrs = perf.calculate(diff_attrs)
    result['98fcpp'] = attrs.pp

    perf.set_accuracy(99)
    attrs = perf.calculate(diff_attrs)
    result['99fcpp'] = attrs.pp

    perf.set_accuracy(100)
    attrs = perf.calculate(diff_attrs)
    result['100fcpp'] = attrs.pp

    result['fullaimpp'] = attrs.pp_aim
    result['fullspeedpp'] = attrs.pp_speed
    result['fullaccpp'] = attrs.pp_accuracy
    result['fullreadingpp'] = attrs.pp_reading

    result['maxcombo'] = diff_attrs.max_combo
    result['difficulty'] = diff_attrs.stars

    if passed_objects is not None and passed_objects <= 0:
        result['pp'] = 0.0
        result['aimpp'] = 0.0
        result['speedpp'] = 0.0
        result['accpp'] = 0.0
        result['readingpp'] = 0.0
    else:
        perf.set_accuracy(acc)
        perf.set_combo(combo)
        if statistics is not None:
            perf.set_n300(statistics.get('great', 0))
            perf.set_n100(statistics.get('ok', 0))
            perf.set_n50(statistics.get('meh', 0))
            perf.set_misses(statistics.get('miss', 0))
            if lazer:
                if statistics.get("large_tick_hit") is not None:
                    perf.set_large_tick_hits(statistics["large_tick_hit"])
                if statistics.get("slider_tail_hit") is not None:
                    perf.set_slider_end_hits(statistics["slider_tail_hit"])
        if passed_objects is not None:
            perf.set_passed_objects(passed_objects)
            attrs = perf.calculate(beatmap)
        else:
            attrs = perf.calculate(diff_attrs)
        result['pp'] = attrs.pp
        result['aimpp'] = attrs.pp_aim
        result['speedpp'] = attrs.pp_speed
        result['accpp'] = attrs.pp_accuracy
        result['readingpp'] = attrs.pp_reading

    result['base_attrs'] = _build_map_attrs(beatmap)
    result['mod_attrs'] = _build_map_attrs(beatmap, mods)

    return result


# 计算pp(ranked or unranked)
async def calculate_pp_if_all_stable(beatmap_id, mods, acc, combo, judge_statistic, Temp=True):

    result = {}

    await fetch_beatmap_file_async_one(beatmap_id, Temp=Temp)

    if Temp:
        file_path = beatmaps_path_tmp / f'{beatmap_id}.osu'
    else:
        file_path = beatmaps_path / f'{beatmap_id}.osu'

    beatmap = rosu.Beatmap(path=str(file_path))
    diff_attrs = rosu.Difficulty(mods=mods, lazer=False).calculate(beatmap)

    perf = rosu.Performance(mods=mods, lazer=False)

    perf.set_n300(judge_statistic['great'])
    perf.set_n100(judge_statistic['ok'])
    perf.set_n50(judge_statistic['meh'])
    perf.set_misses(judge_statistic['miss'])
    perf.set_combo(combo)
    perf.set_accuracy(acc)
    attrs = perf.calculate(diff_attrs)
    result['pp'] = attrs.pp

    perf.set_combo(None)
    perf.set_n300(judge_statistic['great'] + judge_statistic['miss'])
    perf.set_misses(0)
    attrs = perf.calculate(diff_attrs)
    result['fcpp'] = attrs.pp

    perf.set_accuracy(100)
    perf.set_n300(None)
    perf.set_n100(None)
    perf.set_n50(None)
    attrs = perf.calculate(diff_attrs)
    result['100fcpp'] = attrs.pp

    return result


# 计算map在mod影响后bpm ar cs od hp等数值
async def calculate_map_attrs(beatmap_id, mods, Temp=True):

    await fetch_beatmap_file_async_one(beatmap_id, Temp=Temp)

    if Temp:
        file_path = beatmaps_path_tmp / f'{beatmap_id}.osu'
    else:
        file_path = beatmaps_path / f'{beatmap_id}.osu'

    beatmap = rosu.Beatmap(path=str(file_path))

    build_diff = rosu.BeatmapAttributesBuilder()

    build_diff.set_map(beatmap)
    build_diff.set_mods(mods)

    result = build_diff.build()

    diff_attrs = rosu.Difficulty(mods=mods, lazer=False).calculate(beatmap)

    stars = diff_attrs.stars

    max_combo_map = diff_attrs.max_combo

    return {'ar': result.ar,
            'od': result.od,
            'hp': result.hp,
            'cs': result.cs,
            'stars': stars,
            'max_combo_map': max_combo_map,
            }