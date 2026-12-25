"""Offline photo validation and native poll upload tests."""
import base64
from email import policy
from email.parser import BytesParser
import io
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import Mock, patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bot


# A 16x16 baseline JPEG. No image library is needed for the test suite.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAQABADASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD5/wC2"
    "c/hRRRQB/9k=")


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width=16, height=16, extra=b""):
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    pixels = zlib.compress(b"\x00" * ((width + 1) * height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + extra
            + chunk(b"IDAT", pixels) + chunk(b"IEND", b""))


def photo(data, name="picture.png"):
    return {"filename": name, "base64": base64.b64encode(data).decode("ascii")}


def raw_quiz(**fields):
    return json.dumps(dict(version=1, question="Which?", options=["A", "B"],
                           correct_option=2, **fields), ensure_ascii=False).encode()


class PhotoTests(unittest.TestCase):
    def test_png_and_jpeg_without_description(self):
        for data, name, mime in [(png(), "a" * 76 + ".PNG", "image/png"),
                                 (JPEG, "1-a_b.jpg", "image/jpeg"), (JPEG, "v.2.jpeg", "image/jpeg")]:
            with self.subTest(name=name):
                quiz = bot.parse_quiz(raw_quiz(description_photo=photo(data, name)))
                payload, files = bot.poll_request(quiz, 123)
                self.assertEqual(payload["media"], {"type": "photo", "media": "attach://description_photo"})
                self.assertEqual(files, {"description_photo": (name, data, mime)})
                for field in ("description", "description_parse_mode", "explanation_media", "description_photo"):
                    self.assertNotIn(field, payload)
        payload, files = bot.poll_request(bot.parse_quiz(raw_quiz()), 123)
        self.assertNotIn("media", payload)
        self.assertFalse(files)

    def test_multipart_preserves_both_attachments_and_markdown(self):
        quiz = bot.parse_quiz(raw_quiz(
            description_photo=photo(png()), description="*Test* [More]({{telegraph.url}})",
            telegraph={"title": "Page", "text": "Notes"}, explanation="See notes\\.",
            explanation_document={"filename": "notes.md", "text": "# Notes 💡"}))
        payload, files = bot.poll_request(quiz, 123, "https://telegra.ph/Notes")
        body, content_type = bot.multipart(payload, files)
        message = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + body)
        parts = {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}
        self.assertEqual(json.loads(parts["media"].get_payload(decode=True)),
                         {"type": "photo", "media": "attach://description_photo"})
        self.assertEqual(parts["description_photo"].get_payload(decode=True), png())
        self.assertEqual(parts["description_photo"].get_content_type(), "image/png")
        self.assertEqual(parts["description_photo"].get_filename(), "picture.png")
        self.assertEqual(json.loads(parts["explanation_media"].get_payload(decode=True)),
                         {"type": "document", "media": "attach://explanation_file"})
        self.assertEqual(parts["explanation_file"].get_payload(decode=True), "# Notes 💡".encode())
        self.assertEqual(parts["description"].get_payload(), r"*Test* [More](https://telegra\.ph/Notes)")
        self.assertEqual(parts["description_parse_mode"].get_payload(), "MarkdownV2")
        self.assertEqual(parts["explanation_parse_mode"].get_payload(), "MarkdownV2")
        self.assertEqual(parts["allows_revoting"].get_payload(), "false")
        self.assertNotIn(quiz["description_photo"]["base64"].encode(), body)

    def test_invalid_object_name_and_base64(self):
        valid = photo(png())
        bad = [None, 1, [], {}, "url", {"filename": "x.png"}, {"base64": valid["base64"]},
               dict(valid, url="https://example.test/")]
        bad += [dict(valid, filename=n) for n in (
            None, "a" * 77 + ".png", "../a.png", "a\\b.png", "a..b.png", "a/b.png", ".x.png",
            'a".png', "a.png\r\nX: 1", "a.png\n", "å.png", "a.gif", "a.jpg")]
        bad += [dict(valid, base64=b) for b in (
            None, 1, "", ";;;;", "🔹", "data:image/png;base64," + valid["base64"],
            valid["base64"] + "\n", valid["base64"] + "=", valid["base64"][:-1])]
        for index, invalid in enumerate(bad):
            with self.subTest(index=index), self.assertRaisesRegex(bot.ValidationError, "description_photo"):
                bot.parse_quiz(raw_quiz(description_photo=invalid))

    def test_invalid_or_incomplete_image_containers(self):
        for data, name in [(b"other", "a.jpg"), (JPEG[:-2], "a.jpg"), (JPEG, "a.png"),
                           (JPEG[:4] + b"\xff\xff" + JPEG[6:], "a.jpg"),
                           (b"\xff\xd8\xff\xd9", "a.jpg"), (png()[:33], "a.png"),
                           (png()[:-13] + b"!", "a.png"), (png()[:-1] + b"x", "a.png"),
                           (png()[:33] + chunk(b"IEND", b""), "a.png")]:
            with self.subTest(name=name, size=len(data)), self.assertRaises(bot.ValidationError):
                bot.parse_quiz(raw_quiz(description_photo=photo(data, name)))

    def test_photo_dimensions(self):
        for width, height in [(0, 1), (21, 1), (1, 21), (9501, 500)]:
            with self.subTest(width=width, height=height), self.assertRaisesRegex(bot.ValidationError, "dimensions"):
                bot.parse_quiz(raw_quiz(description_photo=photo(png(width, height))))
        for width, height in [(20, 1), (1, 20), (9500, 500)]:
            bot.parse_quiz(raw_quiz(description_photo=photo(png(width, height))))
        tall = JPEG.replace(b"\xff\xc0\x00\x11\x08\x00\x10", b"\xff\xc0\x00\x11\x08\x03\x00")
        with self.assertRaisesRegex(bot.ValidationError, "dimensions"):
            bot.parse_quiz(raw_quiz(description_photo=photo(tall, "test.jpeg")))

    def test_json_budget_separate_from_image(self):
        attachment = photo(png(extra=chunk(b"tEXt", b"Title\0" + b"x" * 200000)))
        for fields in ({}, {"description_photo": attachment}):
            raw = raw_quiz(description="💡", **fields)
            size = bot.MAX_QUIZ_BYTES + (len(attachment["base64"]) if fields else 0)
            raw = raw.ljust(size)
            bot.parse_quiz(raw)
            with self.assertRaisesRegex(bot.ValidationError, "256 KiB"):
                bot.parse_quiz(raw + b" ")
        with patch.object(bot, "MAX_PHOTO_BYTES", len(JPEG)):
            raw = raw_quiz(description_photo=photo(JPEG, "photo.jpg"))
            bot.parse_quiz(raw)
            with self.assertRaisesRegex(bot.ValidationError, "10 MB"):
                bot.parse_quiz(raw_quiz(description_photo=photo(JPEG + b"x", "photo.jpg")))

    def test_download_ceiling_checks_metadata_and_actual_bytes(self):
        api = bot.Telegram("1:test")
        api._opener = Mock()
        api.call = Mock(return_value={"file_size": bot.MAX_JSON_BYTES + 1})
        with self.assertRaises(bot.ValidationError):
            api.download("id")
        api._opener.open.assert_not_called()
        api.call.return_value = {"file_path": "documents/quiz.json"}
        with patch.object(bot, "MAX_JSON_BYTES", 20):
            api._opener.open.return_value = io.BytesIO(b"x" * 21)
            with self.assertRaises(bot.ValidationError):
                api.download("id")

    def test_validate_before_publication_and_send_a_single_poll(self):
        api, publisher = Mock(), Mock()
        publisher.publish.return_value = "https://telegra.ph/Test"
        handler = bot.QuizBot(api, 123, Mock(), publisher)
        update = {"message": {"message_id": 31, "from": {"id": 123}, "chat": {"id": 123, "type": "private"},
                              "document": {"file_name": "quiz.json", "file_id": "test"}}}
        fields = dict(telegraph={"title": "Page", "text": "Notes"}, description="{{telegraph.url}}")
        api.download.return_value = raw_quiz(description_photo=photo(b"invalid"), **fields)
        with self.assertRaises(bot.ValidationError):
            handler.process(update)
        publisher.publish.assert_not_called()
        api.call.assert_not_called()
        large_png = png(extra=chunk(b"tEXt", b"Title\0" + b"x" * 200000))
        api.download.return_value = raw_quiz(description_photo=photo(large_png), **fields)
        update["message"]["document"]["file_size"] = len(api.download.return_value)
        handler.process(update)
        publisher.publish.assert_called_once_with(fields["telegraph"])
        api.call.assert_called_once()
        self.assertEqual(api.call.call_args.args[0], "sendPoll")
        payload, files = api.call.call_args.args[1], api.call.call_args.kwargs["files"]
        body, content_type = bot.multipart(payload, files)
        message = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + body)
        parts = {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}
        self.assertEqual(json.loads(parts["reply_parameters"].get_payload(decode=True)),
                         {"message_id": 31, "allow_sending_without_reply": False})
        self.assertEqual(parts["description_photo"].get_payload(decode=True), large_png)
        self.assertEqual(parts["description"].get_payload(), r"https://telegra\.ph/Test")
        self.assertEqual(parts["is_anonymous"].get_payload(), "true")
        self.assertEqual(parts["protect_content"].get_payload(), "false")
