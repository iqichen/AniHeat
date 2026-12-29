"""Regression for the evidence timestamp of cached seasonal diagnostics."""
import json
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from backend.lib import timeutil
from scripts.maintenance import season_analysis as replay


class ReplayCutoffTests(TestCase):
    def check_cache(self, *, premiere):
        stamp = 1586275199  # 2020-04-07 23:59:59 +08:00
        data = dict(season="2020-01", eval_ts=stamp, half_days=30, videos=[], matched={})
        if premiere:
            data.update(window_basis="premiere", windows={"933": [1575302400, stamp]})
        directory = MagicMock()
        cached = directory.__truediv__.return_value
        cached.is_file.return_value = True
        cached.read_text.return_value = json.dumps(data)
        db = Mock()
        db.execute.return_value = []
        store = Mock()
        store.load_season_targets.return_value = []
        loader = Mock()
        roster = loader.load_season.return_value
        roster.score.return_value = ([], [])
        with patch.multiple(
            replay, Path=Mock(return_value=directory),
            HeatStore=Mock(return_value=store), CharacterHeatEngine=Mock(return_value=loader),
            score_season_pool=Mock(return_value=([], {})),
            open_v2=Mock(return_value=nullcontext(db)),
        ):
            replay.run_season("2020-01")
        loader.load_season.assert_called_once_with("2020-01", known_at=timeutil.from_ts(stamp))
        self.assertEqual(roster.score.call_args.kwargs["eval_ts"], stamp)
        if premiere:
            roster.set_windows.assert_called_once_with(
                {933: [1575302400, stamp]}, replay._begin(replay.date(2020, 1, 1)), stamp
            )
        else:
            roster.set_windows.assert_not_called()

    def test_old_cache_uses_evaluation_time(self):
        self.check_cache(premiere=False)

    def test_premiere_cache_uses_evaluation_time(self):
        self.check_cache(premiere=True)
