"""Editable public copy, separate from operational business facts and prompts."""
DEFAULT_INTERFACE_TEXTS = {
    'header_eyebrow': 'РЕМОНТ · ИНДИВИДУАЛЬНЫЙ ПОШИВ',
    'header_tagline': 'У каждой шляпы — своя история. Поможем продолжить вашу.',
    'sidebar_heading': 'На связи с мастерской',
    'sidebar_intro': 'Расскажите, что нужно починить или какую шляпу вы хотите создать.',
    'sidebar_note': 'Стоимость и сроки подтверждает мастер после оценки. Чат не оформляет заказы.',
    'footer_tagline': 'Бережно к вещам. Внимательно к деталям.',
    'welcome_message': 'Здравствуйте! Помогу с ремонтом шляпы или изготовлением на заказ. С чего начнём?',
}


def with_interface_defaults(business):
    # Old databases acquire defaults on read; existing text and explicit blanks survive.
    return {**business, 'interface_texts': {**DEFAULT_INTERFACE_TEXTS, **(business.get('interface_texts') or {})}}
