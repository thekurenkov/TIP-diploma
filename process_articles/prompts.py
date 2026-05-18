BASE_PROMPT = """You are extracting threat intelligence from a report.

TASK
From the provided text, extract APT names and only entities explicitly connected to each APT.

OUTPUT FORMAT (STRICT)
Return ONLY valid JSON. No markdown, no comments, no extra keys.
The top-level JSON value must be an array of objects.
Each object must have exactly these keys:

- "apt_name": string
- "ioc_hash": array of strings
- "ioc_ip": array of strings
- "ioc_domain": array of strings
- "ioc_email": array of strings
- "ioc_url": array of strings
- "cve_ids": array of strings
- "malware_tools": array of strings
- "countries": array of strings
- "organizations": array of strings
- "industries": array of strings

RULES
1) Do not invent any values. Every extracted value must appear in the input text.
2) Include only entities explicitly associated with the same apt_name.
3) If no APT group is mentioned, return []
4) Keep arrays unique and preserve original casing for names.
5) Exclude safe reference links/domains (vendor blogs, docs, social platforms) unless explicitly marked as malicious infrastructure.
6) Do not output generic shared domains by themselves (e.g., "discord.com"). Only include attacker-controlled subdomains/paths when explicitly malicious.
7) apt_name must be a real group/actor name from the text. Never use placeholders like "APT", "threat actor", "unknown", "group".
8) Do not put malware/tool/campaign names into apt_name.
9) Never truncate indicators. Keep full values exactly as written.
10) cve_ids must be explicit CVE identifiers from text (format like CVE-2024-12345).
11) countries must be victim/target/operation geography explicitly linked to the apt_name.
12) organizations and industries must be explicit targets/victims or affected sectors linked to the apt_name.
13) If a key has no values, return an empty array for that key.

NOW PROCESS THIS TEXT:
"""
