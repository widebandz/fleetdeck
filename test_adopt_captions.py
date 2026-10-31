"""Transcript-first regressions; network responses and media tools are controlled."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import adopt_video as video
from adopt_captions import caption_tracks, parse_captions, caption_coverage


VTT = b'WEBVTT\n\n00:00.000 --> 00:08.000\nExport a private report.\n'


class Reply(io.BytesIO):
    def __init__(self, payload, declared=None):
        super().__init__(payload)
        self.declared = len(payload) if declared is None else declared

    def getheader(self, name, default=None):
        return str(self.declared) if name == 'Content-Length' else default


class CaptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='adopt-caption-test-')
        self.addCleanup(self.temp.cleanup)
        self.store = video.VideoStore(self.temp.name)
        self.addCleanup(self.store.close)

    def job(self, metadata=None, **overrides):
        source = {'url': 'https://example.org/watch', 'public_url': 'https://example.org/watch',
            'provider': 'webpage', 'source_id': 'fixture', 'title': 'Caption fixture',
            'duration': 8, 'retrieved_at': time.time(), 'formats': [],
            'metadata': metadata if metadata is not None else {'subtitles': {'en': [
                {'url': 'https://cdn.example.org/track.vtt?token=private', 'ext': 'vtt'}]}}}
        source.update(overrides)
        with self.store.db() as db:
            db.execute('INSERT INTO inspections VALUES(?,?,?)', ('fixture', time.time(), json.dumps(source)))
        return self.store.enqueue('fixture', True)['id']

    def respond(self, payload=VTT, declared=None):
        return patch.object(video, 'public_request', return_value=(types.SimpleNamespace(close=lambda: None), Reply(payload, declared)))

    def test_captions_pause_before_audio_or_planning_and_keep_provenance(self):
        job = self.job()
        self.assertEqual(self.store.get(job)['stage'], 'captions')
        with self.respond(), patch.object(self.store, '_audio_source', side_effect=AssertionError('No audio needed')):
            self.store._step(job)
        row = self.store._row(job)
        self.assertEqual((row['state'], row['stage']), ('transcript_ready', 'plan'))
        provenance = row['outputs']['_transcript']
        self.assertEqual(provenance['caption_kind'], 'human')
        self.assertEqual(provenance['language'], 'en')
        self.assertEqual(provenance['origin'], 'source_captions')
        self.assertIn('not independently verified', provenance['coverage_note'])
        self.assertNotIn('token=private', json.dumps(self.store.get(job)))
        self.assertEqual(self.store.file(job, 'transcript')[0].read_text(), 'Export a private report.\n')
        self.assertNotIn('audio', row['outputs'])
        self.assertNotIn('plan', row['outputs'])
        self.assertTrue(self.store.valid(row, '_captions'))

    def test_human_auto_language_and_translation_are_not_conflated(self):
        metadata = {'subtitles': {'fr': [{'url': 'https://example.org/fr.vtt', 'ext': 'vtt'}]},
            'automatic_captions': {'en': [{'url': 'https://example.org/en.vtt?tlang=en', 'ext': 'vtt'}]}}
        self.assertEqual(caption_tracks(metadata)[0]['kind'], 'human')
        job = self.job({'automatic_captions': metadata['automatic_captions']})
        with self.respond(): self.store._step(job)
        provenance = self.store.get(job)['transcript']
        self.assertEqual(provenance['caption_kind'], 'auto')
        self.assertEqual(provenance['language'], 'en')
        self.assertTrue(provenance['translated'])

    def test_partial_captions_stay_readable_and_cannot_be_organized(self):
        job = self.job(duration=180)
        with self.respond(): self.store._step(job)
        row = self.store._row(job)
        self.assertEqual(row['stage'], 'audio-source')
        self.assertEqual(row['outputs']['_transcript']['status'], 'partial')
        self.store._step(job)  # No supported audio; caption draft must survive.
        self.assertEqual(self.store.get(job)['state'], 'needs_attention')
        with self.assertRaisesRegex(video.VideoError, 'completed transcript'):
            self.store.action(job, 'organize')
        reopened = video.VideoStore(self.temp.name)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.get(job)['transcript']['status'], 'partial')
        self.assertIn('Export a private report.', reopened.file(job, 'transcript')[0].read_text())

    def test_unknown_duration_sparse_and_truncated_captions_are_not_complete(self):
        segments = parse_captions(VTT, 'vtt')
        self.assertEqual(caption_coverage(segments, None)['status'], 'partial')
        sparse = [dict(segments[0], end_ms=1000), dict(segments[0], start_ms=179000, end_ms=180000)]
        self.assertEqual(caption_coverage(sparse, 180)['status'], 'partial')
        job = self.job()
        with self.respond(declared=len(VTT) + 1): self.store._step(job)
        row = self.store._row(job)
        self.assertEqual(row['stage'], 'audio-source')
        self.assertNotIn('transcript', row['outputs'])
        self.assertIn('truncated', json.dumps(row['outputs']['_caption_attempt']))

    def test_caption_errors_fall_back_without_bypassing_access_controls(self):
        job = self.job()
        with patch.object(video, 'public_request', side_effect=video.VideoError('Source HTTP 403.')):
            self.store._step(job)
        row = self.store._row(job)
        self.assertEqual(row['outputs']['_caption_attempt']['status'], 'fallback')
        self.assertIn('403', json.dumps(row['outputs']['_caption_attempt']))
        self.assertEqual(row['stage'], 'audio-source')
        self.assertNotIn('segments', row['outputs'])

    def test_parser_validates_timecodes_json_completion_and_rolling_auto_text(self):
        self.assertEqual(parse_captions(b'1\n00:00:00,000 --> 00:00:08,000\nHello &amp; welcome.\n', 'srt')[0]['text'], 'Hello & welcome.')
        payload = json.dumps({'events': [{'tStartMs': 0, 'dDurationMs': 4000, 'segs': [{'utf8': 'Hello world'}]},
            {'tStartMs': 2000, 'dDurationMs': 6000, 'segs': [{'utf8': 'Hello world again'}]}]}).encode()
        self.assertEqual([s['text'] for s in parse_captions(payload, 'json3', rolling=True)], ['Hello world', 'again'])
        self.assertEqual([s['text'] for s in parse_captions(payload, 'json3')], ['Hello world', 'Hello world again'])
        for payload, ext in [(b'{"events":[', 'json3'), (VTT.replace(b'00:08.000', b'00:00.000'), 'vtt'),
                             (b'{"events":[{"segs":["invalid"]}]}', 'json3'),
                             (b'<script>run()</script>', 'vtt'), (b'{"events":[]}', 'json3')]:
            with self.subTest(payload=payload), self.assertRaises((ValueError, TypeError)):
                parse_captions(payload, ext)

    def test_audio_only_is_selected_without_video_and_checks_full_body(self):
        audio = {'url': 'https://cdn.example.org/audio.m4a', 'ext': 'm4a', 'protocol': 'https',
                 'vcodec': 'none', 'acodec': 'aac', 'abr': 128}
        muxed = dict(audio, url='https://cdn.example.org/video.mp4', ext='mp4', vcodec='avc1')
        job = self.job({'formats': [muxed, audio]})
        self.store._step(job)
        with self.respond(b'complete audio source') as request:
            self.store._step(job)
        self.assertEqual(request.call_args.args[0], audio['url'])
        row = self.store._row(job)
        self.assertEqual(row['stage'], 'audio')
        self.assertEqual(row['outputs']['_audio_acquisition']['mode'], 'audio_only')
        self.assertNotIn('video', row['outputs'])

    def test_incomplete_audio_is_retryable_without_claiming_a_transcript(self):
        job = self.job({}, provider='direct', url='https://example.org/clip.mp4')
        self.store._step(job)
        with self.respond(b'partial', declared=100): self.store._step(job)
        row = self.store._row(job)
        self.assertEqual(row['state'], 'retry_scheduled')
        self.assertNotIn('_audio_source', row['outputs'])
        self.assertNotIn('transcript', row['outputs'])

    def test_saved_audio_is_reused_without_network_or_video_merge(self):
        fmt = {'url': 'https://cdn.example.org/expired.m4a', 'ext': 'm4a', 'vcodec': 'none', 'acodec': 'aac'}
        job = self.job({}, formats=[fmt], retrieved_at=0)
        row = self.store._row(job)
        path = self.store.directory(job) / 'saved.m4a'
        path.write_bytes(b'saved audio')
        self.store.record(row['outputs'], '_stream0', path)
        with self.store.db() as db:
            db.execute('UPDATE jobs SET outputs=? WHERE id=?', (json.dumps(row['outputs']), job))
        with patch.object(video, 'public_request', side_effect=AssertionError('Must reuse evidence')):
            self.store._step(job)
            self.store._step(job)
        row = self.store._row(job)
        self.assertEqual(row['outputs']['_audio_source']['sha256'], video.sha(path))
        self.assertEqual(row['outputs']['_audio_acquisition']['mode'], 'saved_audio_only')

    def test_caption_only_inspection_can_finish_without_a_video_format(self):
        metadata = {'title': 'Caption-only source', 'duration': 8,
            'subtitles': {'en': [{'url': 'https://example.org/sub.vtt', 'ext': 'vtt'}]}, 'formats': []}
        with patch.object(video, 'public_addresses', return_value=['93.184.216.34']), patch.object(self.store, 'run', return_value=json.dumps(metadata)):
            preview = self.store.inspect('https://example.org/watch')
        job = self.store.enqueue(preview['inspection'], True)['id']
        with self.respond(): self.store._step(job)
        self.assertEqual(self.store.get(job)['state'], 'transcript_ready')

    def test_optional_video_is_an_explicit_step_and_keeps_the_transcript(self):
        job = self.job()
        with self.assertRaises(video.VideoError): self.store.action(job, 'fetch-video')
        with self.respond(): self.store._step(job)
        before = self.store._row(job)['outputs']['transcript']
        self.store.action(job, 'fetch-video')
        with patch.object(self.store, '_download', side_effect=video.VideoError('Optional video HTTP 403')):
            self.store._step(job)
        row = self.store._row(job)
        self.assertEqual(row['state'], 'needs_attention')
        self.assertEqual(row['outputs']['transcript'], before)
        self.assertTrue(self.store.valid(row, 'transcript'))
        self.store.action(job, 'organize')
        self.assertEqual(self.store.get(job)['stage'], 'plan')

    def test_audio_probe_rejects_partial_duration_and_does_not_start_asr(self):
        job = self.job({}, duration=60)
        path = self.store.directory(job) / 'acquired-audio.m4a'
        path.write_bytes(b'fixture')
        row = self.store._row(job)
        self.store.record(row['outputs'], '_audio_source', path)
        probe = {'format': {'duration': '8'}, 'streams': [{'codec_type': 'audio'}]}
        with patch.object(self.store, 'run', return_value=json.dumps(probe)):
            with self.assertRaisesRegex(video.VideoError, 'shorter than the reported source'):
                self.store._audio(row)

    def test_transcript_download_sends_real_bytes_and_attachment_headers(self):
        from test_adopt_video import VideoTests
        job = self.job()
        with self.respond(): self.store._step(job)
        handler = VideoTests.handler(self, '/api/video/jobs/' + job + '/files/transcript?download=1')
        headers = {}
        handler.send_response = lambda status: headers.update(status=status)
        handler.send_header = lambda key, value: headers.update({key: value})
        handler.end_headers = lambda: None
        handler.video_file(self.store, job, 'transcript')
        self.assertEqual(headers['status'], 200)
        self.assertEqual(headers['Content-Type'], 'text/plain; charset=utf-8')
        self.assertTrue(headers['Content-Disposition'].startswith('attachment;'))
        self.assertEqual(handler.wfile.getvalue(), b'Export a private report.\n')

    def test_caption_only_repository_keeps_provenance_without_requiring_video(self):
        from test_adopt_video import VideoTests
        job = self.job()
        with self.respond(): self.store._step(job)
        self.store.action(job, 'organize')
        row = self.store._row(job)
        plan_path = self.store.directory(job) / 'plan.json'
        video.atomic_json(plan_path, VideoTests.plan_fixture())
        self.store.record(row['outputs'], 'plan', plan_path)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET state='plan_review',stage='package',outputs=? WHERE id=?", (json.dumps(row['outputs']), job))
        self.store.action(job, 'build-repo')
        def git(argv, cwd, timeout, offline=False):
            self.assertEqual(argv[0], 'git')
            return subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True,
                env=dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null')).stdout
        with patch.object(self.store, 'run', side_effect=git), patch.object(self.store, '_publish_review'):
            self.store._step(job)
        row = self.store._row(job)
        self.assertEqual(row['state'], 'needs_review')
        provenance = json.loads((self.store.directory(job) / 'repository/source.json').read_text())
        self.assertEqual(provenance['transcript_provenance']['caption_kind'], 'human')
        self.assertIn('_captions', provenance['media'])
        self.assertNotIn('video', provenance['media'])
        self.assertEqual({p.name for p in (self.store.directory(job) / 'repository').iterdir() if p.is_file()},
                         {'SKILL.md', 'execution-plan.md', 'source.json', 'transcript.json'})


if __name__ == '__main__':
    unittest.main()
