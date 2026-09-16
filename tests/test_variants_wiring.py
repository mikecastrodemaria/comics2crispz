"""Variantes {a|b|c} dans comics2crispz (prompt_variants + cz_comic.resolve_panel).

- regle 3: un panneau SANS groupe donne le meme prompt qu'avant et garde seed -1
  (le moteur tire la seed, comme avant);
- les groupes sont developpes AVANT la substitution des @Name: '{@Lea|@Sam}' ne
  cite qu'UN personnage (ses refs, LoRA et negatifs seulement);
- la seed d'un panneau a variantes est fixee et stockee dans panel['seed'], donc
  rendu, storyboard, variation et passe de detail tirent les memes options;
- cote serveur, le spec envoye au moteur ne contient plus d'accolades et la seed
  est sauvegardee dans project.json.

Run: python tests/test_variants_wiring.py
"""
import os
import sys
import shutil
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

import cz_comic as cc  # noqa: E402
import c2c_server  # noqa: E402

CASTING = {
    "Lea": {"desc": "a woman, {red|green} coat", "refs": ["refs/lea.png"],
            "loras": ["lea.safetensors:0.8"], "negative": "beard"},
    "Sam": {"desc": "a man", "refs": ["refs/sam.png"],
            "loras": ["sam.safetensors"], "negative": "makeup"},
}


def _project(text, seed=-1, style=None):
    p = cc.new_project("v", casting={k: dict(v) for k, v in CASTING.items()},
                       style=style or {"prompt_suffix": "comic panel"})
    ch = cc.add_chapter(p, "c")
    page = cc.add_page(p, ch["id"], "splash", texts=[text])
    page["panels"][0]["seed"] = seed
    return p, ch, page, page["panels"][0]


def test_panel_without_group_is_unchanged():
    p, _ch, page, panel = _project("@Sam walks in the rain")
    r = cc.resolve_panel(p, page, panel)
    assert r["prompt"] == "a man walks in the rain, comic panel", r["prompt"]
    assert r["negative"] == "makeup"
    assert r["refs"] == ["refs/sam.png"] and r["loras"] == ["sam.safetensors"]
    assert r["seed"] == -1 and panel["seed"] == -1


def test_panel_with_seed_none_does_not_crash():
    p, _ch, page, panel = _project("@Sam walks", seed=None)
    assert cc.resolve_panel(p, page, panel)["seed"] == -1


def test_group_cites_one_character_only():
    for _ in range(10):
        p, _ch, page, panel = _project("{@Lea|@Sam} waits at the station")
        r = cc.resolve_panel(p, page, panel)
        assert "{" not in r["prompt"] and "|" not in r["prompt"]
        assert r["refs"] in (["refs/lea.png"], ["refs/sam.png"]), r["refs"]
        assert len(r["loras"]) == 1
        assert r["negative"] in ("beard", "makeup")


def test_seed_is_fixed_stored_and_replayed():
    p, _ch, page, panel = _project("{@Lea|@Sam} waits, {day|night}")
    r = cc.resolve_panel(p, page, panel)
    assert r["seed"] >= 0 and panel["seed"] == r["seed"]
    for _ in range(5):
        again = cc.resolve_panel(p, page, panel)
        assert (again["prompt"], again["refs"], again["seed"]) == \
            (r["prompt"], r["refs"], r["seed"])


def test_explicit_seed_is_kept():
    p, _ch, page, panel = _project("{a|b|c|d} tree", seed=1234)
    r = cc.resolve_panel(p, page, panel)
    assert r["seed"] == 1234 and panel["seed"] == 1234


def test_group_in_a_cast_description_fixes_the_seed_too():
    p, _ch, page, panel = _project("@Lea runs")
    r = cc.resolve_panel(p, page, panel)
    assert r["seed"] >= 0 and ("red coat" in r["prompt"] or "green coat" in r["prompt"])


def test_detail_prompt_picks_the_same_option_as_the_render():
    for seed in range(20):
        p, _ch, page, panel = _project("@Lea runs", seed=seed)
        r = cc.resolve_panel(p, page, panel)
        coat = "red coat" if "red coat" in r["prompt"] else "green coat"
        assert coat in cc.detail_prompt(p, panel)


def test_detail_prompt_subject_is_the_picked_character():
    for seed in range(20):
        p, _ch, page, panel = _project("{@Lea|@Sam} waves", seed=seed)
        r = cc.resolve_panel(p, page, panel)
        subject = cc.detail_prompt(p, panel)
        if r["refs"] == ["refs/sam.png"]:
            assert subject == "a man", (seed, subject)
        else:
            assert subject.startswith("a woman"), (seed, subject)


def test_style_and_frameless_suffix_are_expanded():
    p, _ch, page, panel = _project(
        "a butterfly", seed=3,
        style={"prompt_suffix": "{ink|watercolor}", "element_suffix": "{pen|brush} lines",
               "negative": "{photo|3d}"})
    r = cc.resolve_panel(p, page, panel)
    assert "{" not in r["prompt"] and "{" not in r["negative"]
    panel["frameless"] = True
    r = cc.resolve_panel(p, page, panel)
    assert "{" not in r["prompt"] and ("pen lines" in r["prompt"] or "brush lines" in r["prompt"])


def test_sheet_prompt_never_sends_braces():
    prompt, negative = cc.sheet_prompt(CASTING["Lea"], {"prompt_suffix": "{a|b}"}, seed=5)
    assert "{" not in prompt and "{" not in negative


# ------------------------------------------------------------- serveur ---
class _RecordingEngine:
    def __init__(self, d):
        self.specs = []
        self.src = os.path.join(d, "_gen.png")
        Image.new("RGB", (64, 64), "#335577").save(self.src)

    def alive(self):
        return {"ok": True, "supports": {"faces": False}}

    def gen(self, spec):
        self.specs.append(dict(spec))
        return {"ok": True, "images": [self.src], "seed_used": spec.get("seed"),
                "timings": {"total_s": 0.1}, "warnings": []}


def test_server_generate_sends_expanded_text_and_saves_the_seed():
    d = tempfile.mkdtemp(prefix="c2c_var_")
    try:
        p, ch, page, panel = _project("{@Lea|@Sam} under the {sun|moon}")
        cc.save_project(p, d)
        studio = c2c_server.Studio(d, {"engines": {}})
        eng = _RecordingEngine(d)
        studio.engines = {"fake": eng}
        studio.config["engine"] = "fake"
        # storyboard d'abord, puis rendu final: memes options tirees
        res = studio.op_generate({"cid": ch["id"], "pid": page["id"], "storyboard": True})
        assert res["ok"], res
        res = studio.op_generate({"cid": ch["id"], "pid": page["id"], "force": True})
        assert res["ok"], res
        assert len(eng.specs) == 2
        sketch, final = eng.specs
        for spec in (sketch, final):
            assert "{" not in spec["prompt"] and "|" not in spec["prompt"]
        assert sketch["seed"] == final["seed"] and final["seed"] >= 0
        subject = final["prompt"].split(",")[0]
        assert sketch["prompt"].startswith(subject), (sketch["prompt"], final["prompt"])
        saved = cc.find_page(cc.load_project(d), ch["id"], page["id"])["panels"][0]
        assert saved["seed"] == final["seed"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"OK {fn.__name__}")
    print(f"All {len(tests)} variant wiring tests passed.")
