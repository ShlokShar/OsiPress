import csv
import json
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel


class NameIssue(BaseModel):
    provider: str
    name: str
    source_evidence: str
    explanation: str


class ArticleAudit(BaseModel):
    id: str
    issues: list[NameIssue]


class AuditBatch(BaseModel):
    articles: list[ArticleAudit]


def main():
    load_dotenv(Path(__file__).resolve().parents[1] / '.env')
    cache = json.loads(Path('evals/results/gemini_article_text_cache.json').read_text())
    with Path('evals/results/article_provider_full_final.csv').open(encoding='utf-8', newline='') as file:
        rows = list(csv.DictReader(file))
    client = OpenAI(max_retries=0)
    audits = []
    for start in range(0, len(rows), 4):
        group = rows[start:start + 4]
        inputs = [{'id': row['article_id'], 'headline': row['original_headline'],
                   'source_text': cache[row['article_id']],
                   'outputs': {provider: {'headline': row[provider + '_full_headline'],
                                           'summary': row[provider + '_full_summary']}
                               for provider in ('openai', 'gemini') if not row[provider + '_full_error']}}
                  for row in group]
        response = client.responses.parse(
            model='gpt-6-luna', reasoning={'effort': 'none'}, text_format=AuditBatch,
            instructions=('Compare each English headline and summary with its original Persian or Hebrew headline and full article. '
                          'For each provider flag every named person that is not present in the source after transliteration '
                          'or whose identity conflicts with it. Do not flag spelling variants of the same person. '
                          'Do not infer identities from titles or context. Include the exact original source wording as '
                          'evidence when there is a conflicting person, and explain missing names. Return an entry for '
                          'every article, even if no issues are found. Only evaluate provided outputs.'),
            input=json.dumps(inputs, ensure_ascii=False),
        )
        if response.output_parsed is None:
            raise ValueError('Name audit returned no structured output')
        received = {a.id for a in response.output_parsed.articles}
        if received != {item['id'] for item in inputs}:
            raise ValueError('Name audit omitted or duplicated articles')
        audits.extend(item.model_dump() for item in response.output_parsed.articles)
        print('Name audit', min(start + 4, len(rows)), '/', len(rows), flush=True)
    path = Path('evals/results/article_provider_name_audit.json')
    path.write_text(json.dumps(audits, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Wrote', path)


if __name__ == '__main__':
    main()
