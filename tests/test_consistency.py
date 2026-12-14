"""Offline tests. No GPU, account, API access or running ComfyUI required."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import generate
import make_prompt
import qc
import review
import spatial_fx as fx
import storyboard as sb


class Pipeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.board = sb.normalise(sb.from_preset('walk', 'a tiny wooden jointed mannequin', frames=22))
        self.path = self.root/'walk.json'
        sb.save(self.board, self.path)
        self.views = ROOT/'templates/mannequin'
        self.out = self.root/'out'

    def run_job(self, *args):
        argv = ['generate.py', '--storyboard', str(self.path), '--views', str(self.views),
                '--out', str(self.out), '--no-archive', *args]
        with patch.object(sys, 'argv', argv), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return generate.main()

    def test_anatomical_gait(self):
        self.assertEqual(set(self.board['views']), set(fx.VIEWS))
        self.assertNotIn('mirror.py', sb.plan(self.board))
        for v in fx.VIEWS:
            prompt = make_prompt.build_prompt(v, 'walk', self.board['subject'], 2, board=self.board)
            self.assertIn(make_prompt.BODY_AXES[v], prompt)
            self.assertIn('the right heel plants', prompt)
            self.assertNotIn('NEAR foot', prompt)

    def test_no_silent_profile_fallback(self):
        self.views = self.root
        (self.root/'right.png').write_bytes((ROOT/'templates/mannequin/right.png').read_bytes())
        with self.assertRaises(SystemExit):
            self.run_job('--views-wanted', 'left', '--dry')

    def test_duplicate_front_fails_before_submission(self):
        self.views = self.root
        for v in ['front', 'back']:
            (self.root/(v+'.png')).write_bytes((ROOT/'templates/mannequin/front.png').read_bytes())
        with patch.object(generate.h3, 'stage') as stage, self.assertRaises(SystemExit):
            self.run_job('--views-wanted', 'front,back')
        stage.assert_not_called()

    def test_qc_failure_returns_nonzero_and_lock_reaches_graph(self):
        def collect(entry, directory, *args, **kwargs):
            folder = Path(directory)
            folder.mkdir()
            for i in range(21):
                Image.new('RGB', (48, 48), (35, 233, 20)).save(folder/f'frame_{i+1:03}.png')
            return 21, None
        with patch.object(generate.h3, 'stage', return_value='prepared.png'), \
                patch.object(generate.h3, 'submit', return_value='job') as submit, \
                patch.object(generate.h3, 'wait', return_value={'status':{'status_str':'success'}}), \
                patch.object(generate.h3, 'collect', side_effect=collect):
            self.assertEqual(self.run_job('--views-wanted', 'front', '--lock-loop'), 1)
            self.assertEqual(submit.call_args.args[0]['6b']['inputs']['image'], 'prepared.png')
        report = json.loads((self.out/'qc.json').read_text())
        self.assertEqual(report['verdict'], 'fail')
        self.assertIn('expected 22', str(report['failures']))
        with self.assertRaises(SystemExit):
            self.run_job('--dry')

    def test_palette_and_loop_seam(self):
        d = self.root/'front'
        d.mkdir()
        for i in range(5):
            im = Image.new('RGB', (100, 100), '#ff00ff')
            ImageDraw.Draw(im).rectangle((32, 20, 68, 80), 'red' if i < 4 else 'blue')
            im.save(d/f'frame_{i+1:03}.png')
        results, hard, notes = qc.report_frames(str(self.root), (255, 0, 255), ['front', 'back'],
                                                5, {'front':d/'frame_001.png'}, True)
        self.assertIn('back: missing render', hard)
        self.assertIn('frame_005', str(notes))
        self.assertIn('loop seam', str(notes))
        self.assertLess(results['front']['palette_tv']['frame_001.png'], 0.01)

    def test_motion_lag(self):
        a = [0.0]*40
        for i in (5, 6, 8, 18, 27):
            a[i] = 0.04
        b = [0.0]*4 + a[:-4]
        self.assertIn('+4 frames', str(qc.rhythm_notes({'front':{'motion':a}, 'back':{'motion':b}})))
        self.assertEqual(qc.rhythm_notes({'front':{'motion':a}, 'back':{'motion':a}}), [])

    def test_dry_review_is_local(self):
        with patch('urllib.request.urlopen') as call:
            self.assertEqual(self.run_job('--dry'), 0)
            image, views, frames = review.grid(self.out, self.board, self.out/'_ref', True)
            body = review.request_body(self.board, image, views, frames, review.MODEL, 'refs')
            self.assertEqual(frames, [0])
            self.assertFalse(body['store'])
            self.assertNotIn(str(self.out), json.dumps(body))
            call.assert_not_called()

    def test_draft_changes_only_appearance_not_motion(self):
        response = dict(subject='a small blue wooden mannequin',
                        anchors={v: v+' marker' for v in fx.VIEWS})
        draft = review.identity_draft(self.board, response)
        self.assertEqual(self.board['views']['front'], {})
        self.assertEqual(draft['views']['front']['anchor'], 'front marker')
        for key in ['beats', 'seed', 'limits', 'kind', 'frames']:
            self.assertEqual(draft[key], self.board[key])

    def test_incomplete_review_is_not_a_pass(self):
        with patch.dict('os.environ', OPENAI_API_KEY='placeholder'), \
                patch('urllib.request.urlopen', return_value=io.BytesIO(b'{"status":"incomplete"}')):
            with self.assertRaises(ValueError):
                review.submit({})


class Projection(unittest.TestCase):
    def setUp(self):
        self.effect = {'path': [[0, 0, .2, .5], [1, 0, .4, .5]]}
        self.board = {'kind':'one-shot', 'views':['front', 'back'], 'effects':[self.effect]}
        self.atlas = {'meta': {'scale':1}, 'animations':{}}
        self.sheet = Image.new('RGBA', (132, 132))
        for i, v in enumerate(['front','back']):
            frames = [dict(x=x, y=68*i, w=64, h=64, duration=100) for x in (0, 68)]
            self.atlas['animations'][v] = dict(origin=[32,52], bodyHeight=40, frames=frames)
            for f in frames:
                ImageDraw.Draw(self.sheet).rectangle((f['x']+25, f['y']+10, f['x']+39, f['y']+51), 'red')

    def test_camera_axes(self):
        self.assertEqual([fx.project(v, 1, 2, 3) for v in fx.VIEWS],
                         [(-1,-3,2), (1,-3,-2), (2,-3,1), (-2,-3,-1)])

    def test_gap_and_occlusion(self):
        back, front, combined = fx.compose(self.sheet, self.atlas, self.board)
        self.assertEqual(combined.getpixel((32,32)), (255,255,255,255))
        self.assertEqual(combined.getpixel((32,100)), (255,0,0,255))
        self.assertTrue(back.getpixel((32,100))[3])
        self.assertFalse(front.getpixel((32,100))[3])
        self.assertIsNone(combined.crop((64,0,68,132)).getbbox())

    def test_pin_release_preserves_relative_path(self):
        self.effect['pins'] = {'right': [[0, 44, 29]]}
        fx.validate([self.effect])
        for phase, x in [(0,44), (1,52)]:
            _, above = fx.draw_cell((64,64), 'right', (32,52), 40, [self.effect], phase, 1, False)
            self.assertEqual(above.getpixel((x,29)), (255,255,255,255))

    def test_clip_and_mismatched_slots_fail(self):
        self.effect['path'][1][1] = 1.2
        with self.assertRaisesRegex(ValueError, 'clipped'):
            fx.compose(self.sheet, self.atlas, self.board)
        self.atlas['animations']['back']['frames'].pop()
        with self.assertRaisesRegex(ValueError, 'durations'):
            fx.compose(self.sheet, self.atlas, self.board)

    def test_invalid_path_caught_before_render(self):
        board = sb.load(str(ROOT/'templates/beats/orbit.storyboard.json'))
        self.assertEqual(sb.check(board), ([], []))
        board['effects'][0]['path'][1][0] = 0
        self.assertTrue(sb.check(board)[0])


if __name__ == '__main__':
    unittest.main()
