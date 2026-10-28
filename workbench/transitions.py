"""解码器切换的有界画面淡出；不修改媒体时间线。"""
from PySide6.QtGui import QPainter


class SwitchFade:
    def __init__(self, frames=3):
        self.frames = max(0, min(3, frames))
        self.reset()

    def reset(self):
        self.key = self.end_pose = self.previous = self.old = None
        self.start_pts = None

    def present(self, image, key, pts, start_pose, end_pose):
        if key != self.key:
            eligible = (self.frames and self.previous is not None and start_pose
                        and self.end_pose == start_pose and self.previous.size() == image.size())
            self.old = self.previous if eligible else None
            self.start_pts = pts
            self.key = key
        self.end_pose = end_pose
        self.previous = image
        if self.old is None:
            return image
        # 按媒体帧位置推进，重复draw不额外消耗淡出，跳帧时不延长音画时间。
        index = max(0, (pts - self.start_pts) // 1920)
        if index >= self.frames:
            self.old = None
            return image
        result = image.copy()
        painter = QPainter(result)
        painter.setOpacity((self.frames - index) / self.frames)
        painter.drawImage(0, 0, self.old)
        painter.end()
        return result
