"""Expected refusals: the video does not fit for a reason that is not a failure (deleted, logged-in only, a slideshow
without video, a broken file). Such videos are dropped silently — no alert."""


class Unusable(Exception):
    pass
