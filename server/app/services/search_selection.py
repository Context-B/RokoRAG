"""Select authorized evidence across documents within a reference-token budget."""
from uuid import uuid4
from shared.embedding_chunk_target import reference_chunker


def assemble_results(rows, limit, max_tokens=8000, max_excerpts_per_document=2):
    tokenizer = reference_chunker().tokenizer
    documents, seen, reasons = {}, set(), []
    for row in rows:
        if row[3] in seen:
            continue
        seen.add(row[3])
        documents.setdefault(row[0], []).append(row)
    if any(len(group) > max_excerpts_per_document for group in documents.values()):
        reasons.append('per_document_cap')
    ordered = [group[round_number] for round_number in range(max_excerpts_per_document)
               for group in documents.values() if len(group) > round_number]
    results, used = [], 0
    for row in ordered:
        if len(results) == limit:
            reasons.append('excerpt_limit')
            break
        if used == max_tokens:
            reasons.append('token_budget')
            break
        document, chunk, number, text, name, path, distance = row[:7]
        size = tokenizer.count(text)
        shortened = size > max_tokens - used
        if shortened:
            # Decode only complete UTF-8 characters, then recheck the reference count.
            encoded = tokenizer.encoding.encode(text, disallowed_special=())
            text = tokenizer.encoding.decode_bytes(encoded[:max_tokens-used]).decode('utf-8', errors='ignore')
            while text and tokenizer.count(text) > max_tokens - used:
                text = text[:-1]
            size = tokenizer.count(text)
            reasons.append('token_budget')
        if text:
            results.append({'document_id': str(document), 'chunk_id': str(chunk), 'chunk_index': number,
                'text': text, 'source': {'name': name, 'path': path}, 'score': 1-float(distance),
                'shortened': shortened, 'collection_id': str(row[7]) if len(row)>7 and row[7] else None})
            used += size
        if shortened:
            break
    return {'request_id': str(uuid4()), 'results': results, 'truncated': bool(reasons),
        'subject_verified': False, 'returned_excerpts': len(results),
        'returned_documents': len({r['document_id'] for r in results}), 'text_tokens': used,
        'token_encoding': 'cl100k_base', 'limit': limit, 'max_tokens': max_tokens,
        'max_excerpts_per_document': max_excerpts_per_document, 'limiting_reasons': reasons}
