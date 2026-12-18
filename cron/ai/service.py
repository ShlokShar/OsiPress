
import json
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from openai import OpenAI
from openai.types.shared_params import Reasoning

from cron.ai.prompts import (
    CLASSIFY_INSTRUCTIONS,
    EVENT_JUDGE_INSTRUCTIONS,
    EVENT_TITLE_INSTRUCTIONS,
    SUMMARIZE_INSTRUCTIONS,
    TRANSLATE_INSTRUCTIONS
)
from cron.ai.schemas import (
    EventJudge,
    EventTitle,
    HeadlineClassifier,
    Parsed,
    TranslatedHeadline
)
from cron.ai.tools import (
    handle_iranian_date_text,
    handle_iranian_date_references,
)


load_dotenv(Path(__file__).resolve().parents[2] / ".env")


class AIService:
    def __init__(self, model: str = "gpt-5.4-nano",
                 translation_model: str = "gpt-6-luna"):
        self.client = OpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
        )
        self.model = model
        self.translation_model = translation_model
        self.input_tokens = 0
        self.output_tokens = 0
        self.log_call = None

    def record_usage(self, response, operation: str, article_count: int = 1) -> None:
        usage = getattr(response, "usage", None)
        if usage:
            self.input_tokens += getattr(usage, "input_tokens", 0) or 0
            self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        if self.log_call:
            details = getattr(usage, 'output_tokens_details', None) if usage else None
            self.log_call({'provider': 'openai', 'model': response.model,
                           'operation': operation, 'article_count': article_count,
                           'input_tokens': getattr(usage, 'input_tokens', None),
                           'output_tokens': getattr(usage, 'output_tokens', None),
                           'reasoning_tokens': getattr(details, 'reasoning_tokens', None),
                           'fallback': False, 'error': None})

    def record_failure(self, operation: str, exception: Exception, article_count: int = 1) -> None:
        if self.log_call:
            self.log_call({'provider': 'openai', 'model': self.model, 'operation': operation,
                           'article_count': article_count, 'input_tokens': None,
                           'output_tokens': None, 'reasoning_tokens': None,
                           'fallback': False, 'error': type(exception).__name__})


    def classify(self, headline: str) -> bool:
        """
        Classifies if a headline is political at all. Used to filter out
        non-geopolitical articles (e.g. sports, celebrities, lifestyle, etc.)

        :param headline: the headline text which will be classified
        :return: True if the headline is political, False otherwise
        """

        if not headline:
            raise ValueError("Cannot classify an empty headline")

        response = self.client.responses.parse(
            model=self.translation_model,
            reasoning=Reasoning(effort="none"),
            instructions=CLASSIFY_INSTRUCTIONS,
            input=f"Headline: {headline}",
            text_format=HeadlineClassifier
        )
        self.record_usage(response, 'classify')
        parsed = response.output_parsed
        if not parsed:
            raise ValueError("No parsed classification")

        return parsed.political

    def translate_headline(self, headline: str) -> str:
        """
        Translated the headline of the article into English. Uses Luna to
        translate the headline, rather than the default GPT-5.4-Nano.

        :param headline: the headline in its original language
        :return: the headline translated verbatim to English
        """

        if not headline:
            return "No headline found."

        response = self.client.responses.parse(
            model=self.translation_model,
            reasoning=Reasoning(effort="none"),
            instructions=TRANSLATE_INSTRUCTIONS,
            input=f"Headline: {headline}",
            text_format=TranslatedHeadline
        )
        self.record_usage(response, 'headline')

        parsed = response.output_parsed
        if not parsed:
            raise ValueError("No parsed translation.")
        dates = parsed.dates
        translated_headline = parsed.translated_headline

        translated_headline = handle_iranian_date_text(dates,
                                                       translated_headline)

        return translated_headline

    def summarize(self, headline: str, text: str) -> Optional[Parsed]:
        """
        Summarizes the summary of the article into English. Saves quotes that
        reference the article in its original language to back up the
        summary.

        :param headline: the original headline of the article
        :param text: the content of the article
        :return: the summary of the article and a list of references
        """

        if not text:
            return None

        response = self.client.responses.parse(
            model=self.translation_model,
            reasoning=Reasoning(effort="none"),
            instructions=SUMMARIZE_INSTRUCTIONS,
            input=f"Headline:\n{headline}\n\nArticle:\n{text}",
            text_format=Parsed
        )
        self.record_usage(response, 'summary')

        parsed = response.output_parsed
        if not parsed:
            return None
        summary = parsed.summary
        dates = parsed.dates

        parsed.summary = handle_iranian_date_text(dates, summary)

        for i, reference in enumerate(parsed.references_for_translation):
            dates = parsed.references_dates[i]
            try:
                parsed.references_for_translation[i] = (
                    handle_iranian_date_references(dates, reference)
                )
            except ValueError:
                parsed.references_for_translation[i] = parsed.references[i]

        return parsed

    def judge_event(self, fact: str, candidates: list[dict]) -> Optional[int]:
        error = None
        for _ in range(2):
            try:
                response = self.client.responses.parse(
                    model=self.model,
                    instructions=EVENT_JUDGE_INSTRUCTIONS,
                    input=json.dumps({"article_fact": fact, "candidates": candidates}),
                    text_format=EventJudge,
                )
                self.record_usage(response, 'event_judge')
                parsed = response.output_parsed
                if parsed:
                    return parsed.event_id
            except Exception as exception:
                self.record_failure('event_judge', exception)
                error = exception
        raise ValueError("Event judge returned no structured output") from error

    def title_event(self, facts: list[dict], topics: list[dict]) -> EventTitle:
        error = None
        for _ in range(2):
            try:
                response = self.client.responses.parse(
                    model=self.model,
                    instructions=EVENT_TITLE_INSTRUCTIONS,
                    input=json.dumps({"facts": facts, "topics": topics}),
                    text_format=EventTitle,
                )
                self.record_usage(response, 'event_title', len(facts))
                parsed = response.output_parsed
                if parsed:
                    return parsed
            except Exception as exception:
                self.record_failure('event_title', exception, len(facts))
                error = exception
        raise ValueError("Event title call returned no structured output") from error

if __name__ == "__main__":
    ai_service = AIService()
    test_headline = "نشست خبری رئیس‌جمهور در ۳۰ تیر ۱۴۰۵ برگزار می‌شود"
    test_article = (
        "دولت اعلام کرد که نشست خبری رئیس‌جمهور در ۳۰ تیر ۱۴۰۵ برگزار "
        "شد و در آن برنامه‌های اقتصادی جدید کشور مورد بررسی قرار گرفت. "
        "سخنگوی دولت گفت مرحله نخست این برنامه در ۵ مرداد ۱۴۰۵ آغاز "
        "خواهد شد. بر اساس بیانیه رسمی، گزارش نتایج اولیه نیز در ۱۲ "
        "شهریور ۱۴۰۵ منتشر می‌شود."
    )
    translated_headline1 = ai_service.translate_headline(headline=test_headline)
    summary1 = ai_service.summarize(
        headline=test_headline,
        text=test_article,
    )
    print(translated_headline1)
    print(summary1)
