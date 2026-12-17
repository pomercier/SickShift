"""Anti-regression checks for SickShift frontend JS, templates, and CSS overrides."""
from pathlib import Path
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
JS_DIR = REPO_ROOT / "gui" / "slick" / "js"
INC_TOP = REPO_ROOT / "gui" / "slick" / "interfaces" / "default" / "inc_top.tmpl"
DISPLAY_SHOW_JS = JS_DIR / "displayShow.js"
DISPLAY_SHOW_TMPL = INC_TOP.parent / "displayShow.tmpl"
SG_VARS_JS = JS_DIR / "sg_vars.js"
EPISODE_PREVIEW_JS = JS_DIR / "episodePreview.js"
OVERRIDE_CSS = REPO_ROOT / "gui" / "slick" / "css" / "sickshift-override.css"


class FrontendSanityTests(unittest.TestCase):
    def test_inc_top_loads_external_bootstrap_and_override_css(self):
        content = INC_TOP.read_text(encoding="utf-8")
        loader = SG_VARS_JS.read_text(encoding="utf-8")
        self.assertEqual(1, content.count('name="sg-vars"'))
        self.assertEqual(1, content.count("/js/sg_vars.js"))
        self.assertLess(content.index('name="sg-vars"'), content.index("/js/sg_vars.js"))
        self.assertLess(content.index("/js/sg_vars.js"), content.index("/js/inc_top.js"))
        self.assertIn('document.querySelector(\'meta[name="sg-vars"]\').dataset', loader)
        self.assertIn("$.SickShift = {", loader)
        self.assertIn("$.SickShift.loadScript = function", loader)
        self.assertIn("$.SickGear = $.SickShift;", loader)
        for name in ("sbRoot", "sgRoot", "anonURL", "themeSpinner"):
            self.assertIn("window." + name + " = $.SickShift.", loader)
        self.assertIn("sickshift-override.css", content)

    def test_no_first_party_js_uses_unaliased_sickgear_namespace(self):
        offenders = []
        for js_file in sorted(JS_DIR.glob("*.js")):
            text = js_file.read_text(encoding="utf-8", errors="ignore")
            if js_file == SG_VARS_JS:
                # Allow only the deliberate compatibility assignment in the bootstrap.
                text = text.replace("$.SickGear = $.SickShift;", "", 1)
            if "$.SickGear" in text:
                offenders.append(js_file.name)
        self.assertEqual(
            [],
            offenders,
            f"Found $.SickGear in first-party JS (use $.SickShift instead): {offenders}",
        )

    def test_show_detail_initializes_config_before_loading_scripts(self):
        content = DISPLAY_SHOW_TMPL.read_text(encoding="utf-8")
        config = content.index("#set $page_sg_config =")
        payload = content.index("'sg': {'config': $page_sg_config}")
        parser = content.index("/js/page_config.js")
        display = content.index("/js/displayShow.js")
        self.assertLess(config, payload)
        self.assertLess(payload, parser)
        self.assertLess(parser, display)
        for name in ("displayShow.js", "episodePreview.js", "plotTooltip.js",
                     "sceneExceptionsTooltip.js", "ratingTooltip.js"):
            self.assertEqual(1, content.count("/js/" + name), name)
        self.assertIn("#set $cast_list = $show_obj.cast_list", content)
        self.assertIn("cast body glide__slide", content)

    def test_display_show_keeps_season_toggle_and_delete_handlers(self):
        text = DISPLAY_SHOW_JS.read_text(encoding="utf-8", errors="ignore")
        for token in (
            "$.SickShift.qTips = qTips;",
            'button[id*="showseason-"]',
            "/home/season-render",
            ".ep-delete-btn",
            "/home/delete_episode",
        ):
            self.assertIn(token, text, f"Missing expected handler/token in displayShow.js: {token}")

    def test_episode_preview_exposes_keyboard_helpers(self):
        text = EPISODE_PREVIEW_JS.read_text(encoding="utf-8", errors="ignore")
        self.assertIn("window.hideEpisodePreview", text)
        self.assertIn("window.toggleEpisodePreviewMute", text)

    def test_override_css_has_balanced_braces_and_dlstats_fix(self):
        css = OVERRIDE_CSS.read_text(encoding="utf-8", errors="ignore")
        self.assertEqual(css.count("{"), css.count("}"), "Unbalanced braces in sickshift-override.css")
        self.assertIn(".show-dlstats", css)
        self.assertIn("white-space: nowrap", css)
        self.assertIn(".progress-empty", css)

    def test_no_stray_sickgear_python_imports_in_sickshift_package(self):
        import re
        offenders = []
        url_re = re.compile(r"https?://[^\s'\"<>]+", re.I)
        imp_re = re.compile(r"\b(?:import|from)\s+sickgear\b|\bsickgear\.")
        for py_file in sorted((REPO_ROOT / "sickshift").rglob("*.py")):
            cleaned = url_re.sub("", py_file.read_text(encoding="utf-8", errors="ignore"))
            if imp_re.search(cleaned):
                offenders.append(str(py_file.relative_to(REPO_ROOT)))
        self.assertEqual([], offenders, f"Found stray sickgear imports/refs in sickshift/: {offenders}")


if __name__ == "__main__":
    unittest.main()
