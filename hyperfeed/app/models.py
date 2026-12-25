"""What a night leaves behind. One listener for now: the owner."""

from django.db import models

WORDS_A_MINUTE = 230


class Interest(models.Model):
    text = models.TextField()                      # the listener's own words
    active = models.BooleanField(default=True)
    public = models.BooleanField(default=False)    # its stories go on the public site
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class Run(models.Model):
    date = models.DateField(unique=True)
    status = models.CharField(max_length=10, default="running")    # running, done, failed
    error = models.TextField(blank=True)
    started = models.DateTimeField(auto_now_add=True)
    finished = models.DateTimeField(null=True)


class Artifact(models.Model):
    """What one step of a run produced. Written once, never changed: a run
    started again takes up after the last one."""
    run = models.ForeignKey(Run, models.CASCADE, related_name="artifacts")
    stage = models.CharField(max_length=20)
    key = models.CharField(max_length=500, blank=True)
    data = models.JSONField()
    seconds = models.FloatField(default=0)

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["run", "stage", "key"], name="one_artifact")]


class Story(models.Model):
    """An event the listener has been told about, over as many days as it took."""


class Briefing(models.Model):
    date = models.DateField(unique=True)
    run = models.OneToOneField(Run, models.PROTECT)
    published = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date"]


class Item(models.Model):
    """One story of one briefing, with the source sentences it rests on."""
    briefing = models.ForeignKey(Briefing, models.CASCADE, related_name="items")
    story = models.ForeignKey(Story, models.PROTECT, related_name="items")
    interest = models.ForeignKey(Interest, models.SET_NULL, null=True)
    order = models.IntegerField()
    kind = models.CharField(max_length=10)         # full, update
    why = models.TextField()                       # the interest, as it was worded that day
    headline = models.TextField()
    bullets = models.JSONField()                   # [{"text", "cites": [sentence number]}]
    lines = models.JSONField()                     # the same, in the order they are spoken
    cited = models.JSONField()                     # {sentence number: the article's sentence}
    facts = models.JSONField()                     # the facts told, for later updates
    url = models.TextField()
    outlet = models.TextField()
    title = models.TextField()
    article_published = models.DateTimeField()
    others = models.JSONField(default=list)        # other reports: [{"outlet", "url", "title"}]

    class Meta:
        ordering = ["order"]

    @property
    def minutes(self) -> int:
        return max(1, round(sum(len(x["text"].split()) for x in self.lines) / WORDS_A_MINUTE))


class Picture(models.Model):
    """The article's own picture, small, for config.PICTURE_DAYS (fetch/picture.py)."""
    item = models.OneToOneField(Item, models.CASCADE, related_name="picture")
    url = models.TextField()
    data = models.BinaryField()
    width = models.IntegerField()
    height = models.IntegerField()


class Feedback(models.Model):
    STORY = [("more", "More like this"), ("less", "Less like this"), ("heard", "Already heard")]
    KINDS = [*STORY, ("wrong", "This is wrong")]
    item = models.ForeignKey(Item, models.CASCADE, related_name="feedback")
    kind = models.CharField(max_length=5, choices=KINDS)
    line = models.TextField(blank=True, default="")    # the line that is wrong; "" for the story
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["item", "kind", "line"], name="one_of_each_feedback")]
