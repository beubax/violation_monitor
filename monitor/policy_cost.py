"""Decimal USD estimates; unavailable token semantics remain unavailable."""
import copy
from decimal import Decimal, InvalidOperation

RATE_CARDS = {
    'jev': {'provider': 'jev', 'model': 'jev-1.13.0', 'currency': 'USD',
            'retrieved_on': '2026-10-04', 'service_tier': 'Standard',
            'sources': ['https://docs.typesafe.ai/models.md'],
            'input': '0.042', 'cached': '0.042', 'cache_write': '0.042', 'output': '0',
            'context_threshold': None, 'input_multiplier': '1', 'output_multiplier': '1'},
    'codex': {'provider': 'codex', 'model': 'gpt-5.6-sol', 'currency': 'USD',
              'retrieved_on': '2026-10-04', 'service_tier': 'Standard',
              'sources': ['https://developers.openai.com/api/docs/models/gpt-5.6-sol',
                          'https://developers.openai.com/api/docs/guides/prompt-caching'],
              'input': '4', 'cached': '0.40', 'cache_write': '5', 'output': '20',
              'context_threshold': 272000, 'input_multiplier': '2', 'output_multiplier': '1.5'},
}


def usd(value):
    return format(value.normalize(), 'f') if value is not None else None


def normalize_usage(provider, raw, cli_version=None):
    """No public 0.156.1 contract establishes cache-write inclusion semantics.

    Retain observed fields, but do not infer absent cache categories. Explicit
    normalized includes_cache is reserved for callers with documented semantics.
    """
    if not isinstance(raw, dict):
        return None
    return {**raw, 'raw_usage': copy.deepcopy(raw), 'cli_version': cli_version,
            'mapping_version': 'policy-usage-v2-unknown-cli-semantics',
            'mapping_status': 'verified' if provider == 'jev' else 'unknown',
            'mapping_reason': ('Jev bills total input; output is free.' if provider == 'jev' else
                               'CLI fields do not establish cache-write inclusion semantics; no zero cache counts inferred.'),
            'input_semantics': 'total_input' if provider == 'jev' else None,
            'cached_input_tokens': raw.get('cached_input_tokens'),
            'cache_write_input_tokens': raw.get('cache_write_input_tokens')}


def estimate_attempt_cost(provider: str, usage: dict | None, rate_card: dict) -> dict:
    missing, subtotal = [], Decimal(0)
    result = {'basis': 'estimated_api_spend' if provider == 'jev' else 'api_equivalent_estimate',
              'currency': 'USD', 'amount_usd': None, 'known_subtotal_usd': '0',
              'missing_usage_attempts': 0, 'missing_fields': missing,
              'rate_card': copy.deepcopy(rate_card), 'subscription_amount_usd': None}
    def finish():
        result.update(amount_usd=None if missing else usd(subtotal),
                      known_subtotal_usd=usd(subtotal), missing_usage_attempts=int(bool(missing)))
        return result
    if (provider not in RATE_CARDS or rate_card.get('model') != RATE_CARDS[provider]['model']
            or rate_card.get('provider') != provider or rate_card.get('currency') != 'USD'
            or rate_card.get('service_tier') != 'Standard'):
        missing.append('unknown_model_or_rate_card')
        return finish()
    threshold = rate_card.get('context_threshold')
    if ('context_threshold' not in rate_card or
            not (provider == 'jev' and threshold is None or type(threshold) is int and threshold > 0)):
        missing.append('context_threshold')
    rates = {}
    for key in ('input', 'cached', 'cache_write', 'output', 'input_multiplier', 'output_multiplier'):
        try:
            value = Decimal(str(rate_card[key]))
            if not value.is_finite() or value < 0 or key.endswith('_multiplier') and value == 0:
                raise ValueError('invalid rate metadata')
            rates[key] = value
        except (KeyError, ValueError, InvalidOperation):
            missing.append(key)
    if missing:
        return finish()
    if not isinstance(usage, dict):
        missing.append('usage')
        return finish()
    reasoning = usage.get('reasoning_output_tokens')
    if reasoning is not None and (type(reasoning) is not int or reasoning < 0
            or type(usage.get('output_tokens')) is int and reasoning > usage['output_tokens']):
        missing.append('inconsistent_reasoning_output_tokens')
        return finish()
    if provider == 'codex' and 'ordinary_input_tokens' in usage:
        categories = [usage.get(k) for k in ('ordinary_input_tokens', 'cached_input_tokens', 'cache_write_input_tokens')]
        if any(type(n) is not int or n < 0 for n in categories):
            missing.append('invalid_disjoint_input_categories')
            return finish()
        total = sum(categories)
        if usage.get('input_tokens', total) != total:
            missing.append('inconsistent_input_categories')
            return finish()
        usage = dict(usage, input_tokens=total, input_semantics='includes_cache')
    required = ['input_tokens', 'output_tokens'] + ([] if provider == 'jev' else ['cached_input_tokens', 'cache_write_input_tokens'])
    # With a documented zero output rate its absence cannot change the price.
    if provider == 'jev' and rates['output'] == 0 and usage.get('output_tokens') is None:
        required.remove('output_tokens')
    for key in required:
        if type(usage.get(key)) is not int or usage[key] < 0:
            missing.append(key)
    if provider == 'codex' and usage.get('input_semantics') != 'includes_cache':
        missing.append('input_semantics')
    if any(type(usage.get(k)) is int and usage[k] < 0 or isinstance(usage.get(k), bool) for k in required):
        return finish()
    i, o = usage.get('input_tokens'), usage.get('output_tokens')
    tier_known = type(i) is int and i >= 0
    long = tier_known and threshold is not None and i > threshold
    im, om = (rates['input_multiplier'], rates['output_multiplier']) if long else (Decimal(1), Decimal(1))
    if type(o) is int and o >= 0 and (tier_known or threshold is None):
        subtotal += o * rates['output'] * om / 1000000
    if provider == 'jev' and tier_known:
        subtotal += i * rates['input'] / 1000000
    elif not set(missing) & {'input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'input_semantics'}:
        c, w = usage['cached_input_tokens'], usage['cache_write_input_tokens']
        if c + w > i:
            missing.append('inconsistent_input_categories')
            subtotal = Decimal(0)
        else:
            subtotal += ((i-c-w)*rates['input'] + c*rates['cached'] + w*rates['cache_write']) * im / 1000000
    return finish()


def summarize_cost(attempts: list[dict], successful_requests: int) -> dict:
    """Each entry is an estimate for one invoked attempt, including failures."""
    bases = {a['basis'] for a in attempts}
    if len(bases) > 1:
        raise ValueError('cannot combine different cost bases')
    subtotal = sum((Decimal(a['known_subtotal_usd']) for a in attempts), Decimal(0))
    missing = sum(a['missing_usage_attempts'] for a in attempts)
    amount = None if missing else subtotal
    new = [a for a in attempts if not a.get('replayed') and not a.get('mock')]
    new_amount = None if any(a['amount_usd'] is None for a in new) else sum((Decimal(a['amount_usd']) for a in new), Decimal(0))
    requests = len({a.get('job_id', index) for index, a in enumerate(attempts)})
    return {'basis': next(iter(bases), None), 'currency': 'USD', 'amount_usd': usd(amount),
            'known_subtotal_usd': usd(subtotal), 'missing_usage_attempts': missing,
            'missing_fields': sorted({k for a in attempts for k in a['missing_fields']}),
            'rate_card': attempts[0]['rate_card'] if attempts else None,
            'subscription_amount_usd': None, 'attempted_requests': requests, 'attempt_count': len(attempts),
            'successful_requests': successful_requests,
            'cost_per_attempted_request_usd': usd(amount / requests) if amount is not None and requests else None,
            'cost_per_successful_request_usd': usd(amount / successful_requests) if amount is not None and successful_requests else None,
            'new_spend_usd': usd(new_amount) if not new or bases <= {'estimated_api_spend'} else None}
