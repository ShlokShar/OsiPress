import argparse
import csv
import json
from pathlib import Path

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parents[1] / '.env')

from cron.ai.article_provider import ArticleProvider


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cache', default='evals/results/gemini_article_text_cache.json')
    parser.add_argument('--output', default='evals/results/article_provider_full_v2.csv')
    args = parser.parse_args()
    cache_path = Path(args.cache)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache = json.loads(cache_path.read_text(encoding='utf-8')) if cache_path.exists() else {}
    prior = Path('evals/results/gemini_article_comparison.csv')
    with prior.open(encoding='utf-8', newline='') as file:
        original = list(csv.DictReader(file))
    selected = [dict(id=row['article_id'], country=row['country'], outlet=row['outlet'],
                     headline=row['original_headline'], text=cache[row['article_id']]) for row in original]
    results = {item['id']: {'article_id': item['id'], 'country': item['country'],
                             'outlet': item['outlet'], 'original_headline': item['headline']}
               for item in selected}
    totals = {}
    for provider in ('gemini', 'openai'):
        calls = []
        service = ArticleProvider(provider=provider, log_call=calls.append, allow_fallback=False)
        for country in ('Iran', 'Israel'):
            group = [item for item in selected if item['country'] == country]
            for start in range(0, len(group), service.batch_size):
                batch = group[start:start + service.batch_size]
                inputs = [{'id': item['id'], 'country': country, 'headline': item['headline'],
                           'text': item['text']} for item in batch]
                call_start = len(calls)
                output = service.process('process', inputs)
                batch_calls = calls[call_start:]
                for item in batch:
                    row = results[item['id']]
                    prefix = provider + '_full'
                    row[prefix + '_batch_size'] = len(batch)
                    for field in ('input_tokens', 'output_tokens', 'reasoning_tokens'):
                        total = sum(call[field] or 0 for call in batch_calls)
                        row[prefix + '_batch_' + field] = total
                        row[prefix + '_estimated_' + field] = round(total / len(batch), 2)
                    value = output.get(item['id'])
                    row[prefix + '_error'] = '' if value else service.item_errors.get(item['id'], 'missing output')
                    row[prefix + '_dropped'] = json.dumps(value._dropped) if value else ''
                    row[prefix + '_headline'] = value.headline.translated_headline if value else ''
                    row[prefix + '_summary'] = value.article.summary if value else ''
                    row[prefix + '_original_references'] = json.dumps(value.article.references, ensure_ascii=False) if value else ''
                    row[prefix + '_references'] = json.dumps(value.translated_references, ensure_ascii=False) if value else ''
                print(provider, country, min(start + len(batch), len(group)), '/', len(group), flush=True)
        totals[provider] = calls
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(key for row in results.values() for key in row))
    with output_path.open('w', encoding='utf-8', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(results.values())
    print('Wrote', output_path)
    Path(str(output_path) + '.calls.json').write_text(json.dumps(totals, indent=2), encoding='utf-8')
    for provider, calls in totals.items():
        print(provider, 'input', sum(c['input_tokens'] or 0 for c in calls),
              'output', sum(c['output_tokens'] or 0 for c in calls),
              'excluding retries', sum(c['input_tokens'] or 0 for c in calls if not c['retry']),
              sum(c['output_tokens'] or 0 for c in calls if not c['retry']))


if __name__ == '__main__':
    main()
