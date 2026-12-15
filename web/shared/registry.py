"""The parties a party registers by name and lets call it: the hospital's
practices, the startup's recipient hospitals.

Both keep the same two fields, so one abstract model holds them; each party's
concrete model names its own table and its own slug constraint."""

from django.db import models, transaction
from django.utils.text import slugify


class RegisteredCallerManager[Caller: "RegisteredCaller"](models.Manager[Caller]):
    @transaction.atomic
    def add(self, *, name: str) -> Caller:
        """Register a caller by its name, once; the same name again returns the
        existing one. A name whose slug another caller already has is refused."""
        caller = self.filter(name=name).first()
        if caller is None:
            caller = self.model(name=name, slug=slugify(name))
            caller.full_clean()
            caller.save()
        return caller


class RegisteredCaller(models.Model):
    """A party registered by its name, which never changes. It calls as the
    name's slug."""

    name = models.CharField(max_length=100, unique=True)
    # The name the party's app calls as; derived from the name.
    slug = models.SlugField(max_length=100, editable=False)

    class Meta:
        abstract = True

    def __str__(self) -> str:
        return self.name
