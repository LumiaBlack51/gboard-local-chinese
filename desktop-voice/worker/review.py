"""Assemble a single user-controlled review, including very long dictations."""
from dataclasses import replace

from .correct import Review
from .text_policy import blocks


def review_text(lex, text):
    parts = list(blocks(text))
    if len(parts) == 1:
        result = lex.review(text)
    else:
        # The worker never writes a segment into the active editor. Put the
        # segments back together before creating any selectable alternatives.
        outputs, changes, candidates, terms = [], [], [], {}
        start = 0
        for i, part in enumerate(parts):
            segment = lex.review(part)
            outputs.append(segment.default)
            changes.extend(replace(e, start=e.start+start, end=e.end+start) for e in segment.auto)
            for term in segment.terms:
                if len(terms) < 3:
                    terms.setdefault(term, None)
            for alternative, edit in segment.alternatives:
                if len(candidates) >= 5:
                    break
                if edit is not None:
                    edit = replace(edit, start=edit.start+start, end=edit.end+start)
                candidates.append((i, alternative, edit))
            start += len(part)
        alternatives = [(''.join(outputs[:i]+[alt]+outputs[i+1:]), edit)
                        for i, alt, edit in candidates]
        result = Review(text, ''.join(outputs), alternatives,
                        list(terms)[:5-len(alternatives)], changes)

    return result
