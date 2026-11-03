"""SCM Roulette: navigating tabs stops only hero video/audio, not wheel state.

This source-level regression suite has no production DB or Telegram calls.
"""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parent.parent


class RouletteMediaPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.js = (ROOT / "roulette.js").read_text(encoding="utf-8")
        self.py = (ROOT / "roulette.py").read_text(encoding="utf-8")
        self.html = (ROOT / "roulette.html").read_text(encoding="utf-8")

    def test_video_is_paused_outside_home_even_when_app_visible(self):
        self.assertIn(
            "const onVisibleHome=()=>!document.hidden&&(!document.body.dataset.page||document.body.dataset.page==='home')",
            self.js,
        )
        self.assertIn("syncHeroVideoPlayback=()=>{", self.js)
        self.assertIn("if(!onVisibleHome()){", self.js)
        self.assertIn("if(!heroVideo.paused)heroVideo.pause();", self.js)
        self.assertIn("stopBassAnimation();", self.js)
        self.assertIn("hero?.classList.remove('music-active');", self.js)
        self.assertIn("heroAudioContext.suspend().then(", self.js)

    def test_navigation_and_visibility_use_same_controller(self):
        self.assertIn(
            "currentPage=page;document.body.dataset.page=page;scrollContentTop();\n updateVisibleViewport();\n syncHeroVideoPlayback();",
            self.js,
        )
        self.assertIn("document.addEventListener('visibilitychange',syncHeroVideoPlayback);", self.js)
        self.assertIn("syncHeroVideoPlayback();\n  if(!state.registered)showRegistrationGuide();", self.js)
        self.assertIn("if(heroVideo.paused)playVideo();", self.js)
        self.assertIn("if(!onVisibleHome()||!videoWantsPlay||!heroVideo.paused)return;", self.js)
        self.assertIn("if(onVisibleHome())heroAudioContext.resume().then(runBassAnimation)", self.js)

    def test_sound_preference_is_not_reset_on_tab_change(self):
        self.assertIn("heroVideo.muted=!heroVideo.muted;", self.js)
        self.assertIn("heroSoundToggle.dataset.muted=String(muted);", self.js)
        video_controller = self.js.rsplit("syncHeroVideoPlayback=()=>{", 1)[1].split(
            "heroSoundToggle?.addEventListener('pointerdown'", 1
        )[0]
        self.assertNotIn("heroVideo.muted=", video_controller)
        self.assertNotIn("heroVideo.currentTime=", video_controller)

    def test_spinning_and_server_prizes_are_independent(self):
        self.assertIn("if(spinning&&page!==currentPage)return;", self.js)
        self.assertIn("const out=await api('/api/roulette/spin','POST',{request_key:key});", self.js)
        self.assertIn("activeWheelAnimation=node.animate(", self.js)
        self.assertIn("if(out.config){\n   state.config=out.config;", self.js)
        self.assertNotIn("paintedWheelSignature='';\n   drawWheel()", self.js)
        self.assertIn("if(signature===paintedWheelSignature)return;", self.js)

    def test_static_prize_and_history_nodes_are_reused(self):
        self.assertIn("if(prizesSignature!==renderedPrizeListSignature){", self.js)
        self.assertIn("if(historySignature!==renderedHistorySignature){", self.js)

    def test_slow_roulette_requests_are_measured_without_private_data(self):
        self.assertIn("def _timed_roulette_api(handler):", self.py)
        self.assertIn("SLOW_ROULETTE_API path=%s duration_ms=%.0f", self.py)
        self.assertIn("_timed_roulette_api(_offload(fn))", self.py)
        self.assertIn("now - _RL_SLOW_LOG_TS.get(path, -1e9) >= 60", self.py)
        self.assertIn("/roulette.js?v=20261103-energy-boost-status", self.html)


if __name__ == "__main__":
    unittest.main()
