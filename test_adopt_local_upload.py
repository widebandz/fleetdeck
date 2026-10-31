"""Local file uploads (POST /api/video/upload) and longer limits for Adopt's video worker."""
import io
import json
import subprocess
import unittest
from unittest.mock import patch

import adopt_video as video
from test_adopt_video import VideoTests


def tone(path, seconds=2, video_stream=False):
    """A real media file: a sine tone, optionally muxed with a black video track."""
    args = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={seconds}']
    if video_stream:
        args += ['-f', 'lavfi', '-i', f'color=c=black:s=64x64:d={seconds}', '-shortest', '-c:v', 'libx264', '-pix_fmt', 'yuv420p']
    subprocess.run(args + [str(path)], check=True)
    return path.read_bytes()


class LocalUploadTests(VideoTests):
    def upload(self, data, name, token=None, **headers):
        h = self.handler('/api/video/upload', {}, **{'X-Adopt-Token': token if token is not None else self.store.token,
                                                     'X-Filename': name, 'Content-Length': str(len(data)), **headers})
        h.rfile = io.BytesIO(data)
        handled = h.video_upload()
        self.assertTrue(handled)
        status, value, _ = h.result
        return status, json.loads(value)

    def test_audio_file_uploads_inspects_and_runs_from_the_audio_stage(self):
        data = tone(self.store.root / 'fixture.wav')
        status, body = self.upload(data, 'Voice%20memo.wav')
        self.assertEqual(status, 200, body)
        preview = body['preview']
        self.assertEqual(preview['title'], 'Voice memo.wav')
        self.assertAlmostEqual(preview['duration'], 2, delta=0.2)
        self.assertIn('Local file', preview['source_url'])
        job = self.store.enqueue(preview['inspection'], True)
        row = self.store._row(job['id'])
        self.assertEqual(row['source']['provider'], 'local')
        outputs = self.store._captions(row)                  # no captions: falls through
        self.assertEqual(outputs['_caption_attempt']['status'], 'fallback')
        row['outputs'] = outputs
        outputs = self.store._audio_source(row)              # the upload becomes the audio source
        self.assertEqual(outputs['_audio_acquisition']['mode'], 'local_upload')
        moved = self.store.directory(job['id']) / outputs['_audio_source']['path']
        self.assertEqual(moved.read_bytes(), data)
        self.assertEqual(list((self.store.root / 'uploads').glob('*')), [])
        row['outputs'] = outputs
        outputs = self.store._audio(row)                     # real ffprobe + ffmpeg to 16 kHz wav
        self.assertTrue((self.store.directory(job['id']) / 'audio.wav').is_file())

    def test_video_file_is_recognised_as_video(self):
        data = tone(self.store.root / 'fixture.mp4', video_stream=True)
        status, body = self.upload(data, 'clip.mp4')
        self.assertEqual(status, 200, body)
        self.assertIn('video', body['preview']['source_url'])

    def test_same_file_uploaded_twice_returns_the_existing_job(self):
        data = tone(self.store.root / 'fixture.mp3')
        first = self.store.enqueue(self.upload(data, 'a.mp3')[1]['preview']['inspection'], True)
        second = self.store.enqueue(self.upload(data, 'renamed.mp3')[1]['preview']['inspection'], True)
        self.assertEqual(first['id'], second['id'])

    def test_upload_guards(self):
        data = tone(self.store.root / 'fixture.wav')
        self.assertEqual(self.upload(data, 'x.wav', token='wrong')[0], 403)
        self.assertEqual(self.upload(data, 'x.exe')[0], 400)
        self.assertEqual(self.upload(data, '../x.wav')[0], 400)
        with patch.object(video, 'MAX_UPLOAD', 10):
            self.assertEqual(self.upload(data, 'x.wav')[0], 413)
        self.assertEqual(self.upload(b'not media at all', 'x.wav')[0], 400)
        self.assertEqual(list((self.store.root / 'uploads').glob('*')), [])

    def test_file_without_audio_is_rejected(self):
        path = self.store.root / 'silent.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=black:s=64x64:d=1',
                        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)
        status, body = self.upload(path.read_bytes(), 'silent.mp4')
        self.assertEqual(status, 400)
        self.assertIn('no readable audio', body['error'])

    def test_length_limit_is_configurable_and_reported(self):
        data = tone(self.store.root / 'fixture.wav', seconds=3)
        with patch.object(video, 'MAX_SECONDS', 2):
            status, body = self.upload(data, 'long.wav')
        self.assertEqual(status, 400)
        self.assertIn('longer than', body['error'])

    def test_long_recordings_get_a_proportional_processing_budget(self):
        self.assertEqual(video.active_budget({'duration': 60}), video.SHORT_ACTIVE_SECONDS)
        self.assertEqual(video.active_budget({'duration': 4 * 3600}), 4 * 3600)
        self.assertEqual(video.active_budget({'duration': 30 * 60}), video.LONG_ACTIVE_SECONDS)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for name in loader.getTestCaseNames(LocalUploadTests):
        if name in LocalUploadTests.__dict__:
            suite.addTest(LocalUploadTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
