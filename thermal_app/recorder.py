"""MP4 video recording of the rendered view, in a background thread."""

import queue
import threading
import time

import cv2
import numpy as np


class VideoRecorder:
    """Writes RGB frames to an H.264 MP4 (MPEG-4 fallback) at a constant frame rate.

    The camera delivers frames at a slightly irregular rate (and none at all while
    the view is frozen), so frames are repeated or dropped against the wall clock
    to keep the video in real time.
    """

    def __init__(self, path: str, size: tuple[int, int], fps: float = 25.0):
        self.path = path
        self.size = size
        self.fps = fps
        self._writer = None
        for fourcc in ("avc1", "mp4v"):
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*fourcc), fps, size)
            if writer.isOpened():
                self._writer = writer
                break
            writer.release()
        if self._writer is None:
            raise RuntimeError(f"cannot create video file {path}")
        self.started = time.monotonic()
        self.frames_written = 0
        self._last = None
        self._queue: queue.Queue = queue.Queue(maxsize=200)
        self._thread = threading.Thread(target=self._run, name="video-writer", daemon=True)
        self._thread.start()

    def _due(self) -> int:
        return int((time.monotonic() - self.started) * self.fps) + 1

    def _put(self, frame, count):
        try:
            self._queue.put_nowait((frame, count))
        except queue.Full:  # encoder can't keep up; drop rather than stall the GUI
            pass
        self.frames_written += count

    def add(self, rgb: np.ndarray) -> None:
        if rgb.shape[1] != self.size[0] or rgb.shape[0] != self.size[1]:
            return
        due = self._due()
        if self._last is not None and due - 1 > self.frames_written:
            self._put(self._last, due - 1 - self.frames_written)   # fill a gap with the previous frame
        if due > self.frames_written:
            self._put(rgb, 1)
        self._last = rgb

    def stop(self) -> float:
        """Finish the file; returns its duration in seconds."""
        if self._last is not None and self._due() > self.frames_written:
            self._put(self._last, self._due() - self.frames_written)
        self._queue.put((None, 0))
        self._thread.join()
        self._writer.release()
        return self.frames_written / self.fps

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def _run(self):
        while True:
            frame, count = self._queue.get()
            if frame is None:
                return
            bgr = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
            for _ in range(count):
                self._writer.write(bgr)
