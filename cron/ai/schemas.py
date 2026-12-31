
import re

from pydantic import (
    AliasChoices, BaseModel,
    Field, PrivateAttr, field_validator, model_validator
)

from cron.ai.tags import ALLOWED_TAGS


class IranianDate(BaseModel):
    year: int = Field(
        ge=1,
        description="Solar Hijri year from a complete date.",
    )
    month: int = Field(
        ge=1,
        le=12,
        description="Numeric Solar Hijri month from 1 through 12.",
    )
    day: int = Field(
        ge=1,
        le=31,
        description="Day from a complete Solar Hijri date.",
    )


class DateModel(BaseModel):
    dates: list[IranianDate] = Field(
        description=(
            "Only Solar Hijri dates whose year, month, and day are explicitly "
            "present in one non-range expression; never infer a component. "
            "Ordered to match DATE_0, DATE_1, and subsequent placeholders."
        )
    )


class HeadlineClassifier(BaseModel):
    political: bool = Field(description="whether a headline is political")


class NeutralFact(BaseModel):
    actors: list[str]
    action: str
    target: str | None
    location: str | None
    date: str | None
    fact_line: str | None = Field(validation_alias=AliasChoices("fact_line", "fact"), serialization_alias="fact")

    @field_validator("fact_line", mode="before")
    @classmethod
    def reject_refusals(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            value = value.strip()
            refusal = re.match(r"^(?:this article cannot be summari[sz]ed|unable to summari[sz]e|insufficient (?:information|content|text))\b", value, re.IGNORECASE)
            missing_content = re.match(r"^(?:the article|the provided text) (?:does not|contains only)\b", value, re.IGNORECASE) and re.search(r"\b(?:summari[sz]|factual|development|report|article content|information)\w*", value, re.IGNORECASE)
            if not value or refusal or missing_content:
                return None
        return value


class EventJudge(BaseModel):
    event_id: int | None


class EventTitle(BaseModel):
    title: str
    topic_id: int | None


class Parsed(BaseModel):
    has_factual_content: bool
    dates: list[IranianDate] = Field(
        description=(
            "Only Solar Hijri dates whose year, month, and day are explicitly "
            "present in one non-range expression; never infer a component. "
            "Ordered to match DATE_0, DATE_1, and subsequent placeholders."
        )
    )
    references: list[str] = Field(
        max_length=3, description="At most three exact excerpts, each at most 40 words"
    )
    references_for_translation: list[str] = Field(
        max_length=3,
        description=(
            "Copies of the references in the same order, with complete Solar "
            "Hijri dates replaced by placeholders for translation. "
            "Placeholder numbering restarts at DATE_0 in each reference."
        )
    )
    references_dates: list[list[IranianDate]] = Field(
        max_length=3,
        description=(
            "One list per translated reference containing only complete, "
            "non-range Solar Hijri dates with three explicit components. Each "
            "inner list matches that reference's ordered placeholders."
        )
    )
    tags: list[ALLOWED_TAGS] = Field(
        description="a list of tags from the article"
    )
    summary: str = Field(description="Summary of the article")
    neutral_fact: NeutralFact

    @model_validator(mode="after")
    def clear_fact_without_content(self):
        if not self.has_factual_content:
            self.neutral_fact.fact_line = None
        return self


class TranslatedHeadline(DateModel):
    translated_headline: str = Field(
        description="headline translated verbatim to English"
    )


class ClassifiedItem(BaseModel):
    id: str
    political: bool


class ProcessedItem(BaseModel):
    _dropped: dict[str, int] = PrivateAttr(default_factory=dict)
    id: str
    headline: TranslatedHeadline
    article: Parsed
    translated_references: list[str] = Field(max_length=3)


class ClassificationBatch(BaseModel):
    items: list[ClassifiedItem]


class ProcessedBatch(BaseModel):
    items: list[ProcessedItem]
