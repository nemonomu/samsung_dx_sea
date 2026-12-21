"""Conservative Amazon TV screen-size and page-identity helpers."""

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def page_identity_matches(tree, requested_asin, landing_asin):
    requested = str(requested_asin or '').strip().upper()
    landing = str(landing_asin or '').strip().upper()
    if not requested or requested != landing:
        return False
    values = {str(value).strip().upper() for value in tree.xpath(
        "//input[@id='ASIN' and @name='ASIN']/@value"
    ) if str(value).strip()}
    return not values or values == {requested}


def normalize_size(value, *, bare=False):
    if not value:
        return None
    text = re.sub(r'\s+', ' ', str(value)).strip()
    if re.search(r'\d\s*["″]?\s*[dwh]\b|\d\s*[x×]\s*\d', text, re.I):
        return None
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(?:-\s*)?(inches|inch|in|cm|["“”″])\s*', text, re.I)
    if not match and bare:
        match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*', text)
    if not match:
        return None
    try:
        size = Decimal(match.group(1))
        if match.lastindex >= 2 and (match.group(2) or '').lower() == 'cm':
            size = (size / Decimal('2.54')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if not Decimal('10') <= size <= Decimal('150'):
            return None
        return f"{format(size, 'f').rstrip('0').rstrip('.') if '.' in format(size, 'f') else format(size, 'f')} inches"
    except InvalidOperation:
        return None


def _text(node):
    return re.sub(r'\s+', ' ', ' '.join(node.itertext())).strip()


def page_title(tree):
    return re.sub(r'\s+', ' ', tree.xpath('string(//*[@id="productTitle"])')).strip()


def names_match(listing_name, detail_name):
    def normalized(value):
        return re.sub(r'\s+', ' ', value or '').strip().casefold()
    return bool(normalized(listing_name) and normalized(listing_name) == normalized(detail_name))


def title_size(title):
    if not title:
        return None
    sizes = set()
    pattern = r'(?<![\w.])(\d+(?:\.\d+)?)\s*-?\s*(inches|inch|in|["“”″])(?=\s|\W|$)'
    for match in re.finditer(pattern, title, re.I):
        size = normalize_size(match.group(0))
        if size:
            sizes.add(size)
    # The reported product title ends in "Bundle (50)"; only an isolated
    # final parenthesized number is eligible, never numbers in model IDs.
    paren = re.search(r'\((\d+(?:\.\d+)?)\)\s*$', title)
    if paren:
        size = normalize_size(paren.group(1), bare=True)
        if size:
            sizes.add(size)
    return next(iter(sizes)) if len(sizes) == 1 else None


def selected_option_size(tree):
    nodes = tree.xpath(
        "//*[@id='variation_size_name']//*[contains(concat(' ',normalize-space(@class),' '),' selection ')]"
        " | //*[@id='inline-twister-expanded-dimension-text-size_name']"
        " | //*[@id='variation_size_name']//*[(@aria-checked='true' or @aria-selected='true'"
        " or contains(concat(' ',normalize-space(@class),' '),' swatchSelect '))"
        " and not(ancestor::*[@aria-hidden='true'])]"
    )
    candidates = set()
    for node in nodes:
        value = _text(node)
        # Selected swatches may also contain a price. Restrict the candidate
        # to one explicitly unit-labelled size, never the price itself.
        matches = re.findall(r'(?<![\w.])\d+(?:\.\d+)?\s*-?\s*(?:inches|inch|cm|["“”″])', value, re.I)
        for match in matches:
            normalized = normalize_size(match)
            if normalized:
                candidates.add(normalized)
    return next(iter(candidates)) if len(candidates) == 1 else None


def page_screen_sizes(tree):
    """Read all Screen Size table rows, retaining conflicting positions."""
    results = []
    for row in tree.xpath('//tr'):
        cells = row.xpath('./th|./td')
        if len(cells) < 2:
            continue
        label = _text(cells[0]).strip(' :').casefold()
        if label == 'screen size':
            raw = _text(cells[1])
            results.append((raw, normalize_size(raw, bare=True)))
    return results


def choose_screen_size(tree, listing_name, master_size, requested_asin, landing_asin, fallback_spec=None):
    """Return final value, source, page value, and independent evidence."""
    evidence = {'requested_asin': requested_asin, 'landing_asin': landing_asin}
    if not page_identity_matches(tree, requested_asin, landing_asin):
        evidence['reason'] = 'asin_mismatch_or_unknown'
        return None, None, None, evidence
    title = page_title(tree)
    same_name = names_match(listing_name, title)
    option = selected_option_size(tree) if same_name else None
    name_size = title_size(title) if same_name else None
    specs = page_screen_sizes(tree)
    if not specs and fallback_spec:
        specs = [(str(fallback_spec), normalize_size(fallback_spec, bare=True))]
    valid = {value for _, value in specs if value}
    evidence.update(option=option, title_size=name_size, same_name=same_name,
                    spec_values=[raw for raw, _ in specs], master=master_size)
    if len(valid) > 1:
        evidence['reason'] = 'screen_size_positions_conflict'
        return None, None, None, evidence
    spec = next(iter(valid)) if valid else None
    if option and name_size and option == name_size:
        evidence['reason'] = 'option_title_match' if not spec or spec == option else 'option_spec_conflict'
        return option, 'OPTION_TITLE', spec, evidence
    if spec:
        evidence['reason'] = 'screen_size' if not option or option == spec else 'option_spec_conflict'
        return spec, 'SCREEN_SIZE', spec, evidence
    if option and not name_size:
        evidence['reason'] = 'selected_option'
        return option, 'OPTION', None, evidence
    if name_size and not option:
        evidence['reason'] = 'product_title'
        return name_size, 'TITLE', None, evidence
    master = normalize_size(master_size, bare=True)
    evidence['reason'] = 'master_fallback' if master else 'no_screen_size'
    return master, 'MST' if master else None, None, evidence


def exact_item_model_number(tree):
    values = set()
    for row in tree.xpath('//tr'):
        cells = row.xpath('./th|./td')
        if len(cells) < 2 or _text(cells[0]).strip(' :').casefold() != 'item model number':
            continue
        value = _text(cells[1]).strip(' :')
        if re.fullmatch(r'(?=.*\d)[A-Za-z0-9][A-Za-z0-9._/-]{2,99}', value):
            values.add(value)
    return next(iter(values)) if len(values) == 1 else None
