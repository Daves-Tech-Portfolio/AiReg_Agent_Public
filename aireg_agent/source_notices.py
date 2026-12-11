"""Display conditions for exact expanded corpus editions."""

OGL = (
    "Contains public sector information licensed under the Open Government Licence v3.0. "
    "Selected passages are from the Act as enacted.",
    "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/",
)

EU_OJ = (
    "Source: EUR-Lex / European Union, original English Official Journal text. Formatting normalized.",
    "https://eur-lex.europa.eu/content/legal-notice/legal-notice.html",
)
UK_DATED = (
    "Contains public sector information licensed under the Open Government Licence v3.0. "
    "Selected passages are from the dated revised edition.",
    OGL[1],
)
AU_REGISTER = (
    "Source: Commonwealth of Australia, Federal Register of Legislation, under CC BY 4.0. "
    "Selected passages with formatting normalized.",
    "https://www.legislation.gov.au/terms-of-use",
)

SOURCE_REUSE = {
    "eu-ai-act-02024r1689-20260727-en": (
        "Source: EUR-Lex / European Union, consolidated English AI Act text dated 27 July 2026, "
        "reused under CC BY 4.0 with formatting normalized. "
        "The consolidated text is a documentation tool with no independent legal effect. "
        "The original and amending Official Journal acts govern.",
        "https://creativecommons.org/licenses/by/4.0/",
    ),
    "eu-dora-32022r2554-oj-en": EU_OJ,
    "eu-ccd2-32023l2225-oj-en": EU_OJ,
    "eu-eecc-32018l1972-oj-en": EU_OJ,
    "eu-crd-02011l0083-20260927-en": (
        "Source: EUR-Lex / European Union, English consolidated text under CC BY 4.0. "
        "Formatting normalized. The original and amending Official Journal texts govern.",
        "https://creativecommons.org/licenses/by/4.0/",
    ),
    "uk-dmcca-2024-enacted": OGL,
    "uk-pecr-20261210": UK_DATED,
    "uk-fsma-s19-20261210": UK_DATED,
    "au-apra-cps230-2026": AU_REGISTER,
    "au-electronic-transactions-act-20251205": AU_REGISTER,
    "au-telecommunications-act-vol2-20261027": AU_REGISTER,
    "au-spam-act-20160310": AU_REGISTER,
    "au-consumer-law-20261027": AU_REGISTER,
    "uk-dpa-2018-enacted": OGL,
    "uk-duaa-2025-enacted": OGL,
    "intl-coe-ai-convention-225-2024": (
        "Source: Council of Europe Treaty Office, Convention No. 225, authentic English text.",
        "https://www.coe.int/en/web/portal/copyright-licensing-permissions",
    ),
    "au-oaic-app11-guidance-2025": (
        "Office of the Australian Information Commissioner website – www.oaic.gov.au. "
        "Excerpted from the APP Guidelines with formatting normalized, under CC BY 4.0.",
        "https://creativecommons.org/licenses/by/4.0/",
    ),
    "nist-ai-rmf-1-0-2023": (
        "Source: National Institute of Standards and Technology, AI Risk Management Framework 1.0. "
        "This is a voluntary framework. NIST does not endorse this service.",
        "https://www.nist.gov/open/license",
    ),
}


def source_reuse(source_id):
    """Return platform-owned notice text and a pinned terms link for a captured edition."""
    notice = SOURCE_REUSE.get(source_id)
    return {"reuseNotice": notice[0], "reuseTermsUrl": notice[1]} if notice else {}
