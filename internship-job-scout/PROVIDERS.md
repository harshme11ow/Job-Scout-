# Employer feeds in Job Scout V2.1

The [source coverage report](SOURCE_COVERAGE_REPORT.md) lists the employers that passed a live check. Verification shows that the documented endpoint returned a usable snapshot on the check date. Openings change independently.

| Provider | Access and snapshot behavior |
|---|---|
| Greenhouse | Public board API. Large boards can use a lightweight list, followed by details for plausible internships. [Job Board API](https://developers.greenhouse.io/job-board.html) |
| Lever | Public postings API. The listing title may be in the text field. [Postings API](https://github.com/lever/postings-api) |
| Ashby | Published Jobs API. Unlisted entries are ignored and primary location metadata is retained. [Job Postings API](https://developers.ashbyhq.com/docs/public-job-posting-api) |
| SmartRecruiters | Public Posting API based on the verified brand identifier. Uses offset pagination and selective details. [Endpoints](https://developers.smartrecruiters.com/docs/endpoints) · [Access and paging](https://developers.smartrecruiters.com/docs/customer-overview) · [Rate limits](https://developers.smartrecruiters.com/docs/rate-limiting) |
| Recruitee | Published-jobs XML export. The Careers Site JSON interface has separate authentication requirements. Employer XML checks were unavailable on this workstation. [XML export](https://support.recruitee.com/en/articles/8206006-faq-data-export) · [Authentication](https://docs.recruitee.com/reference/authentication-1) |
| Personio | The employer must publish its careers XML. No Personio tenant is enabled in the default U.S. directory. [Personio XML](https://support.personio.de/hc/en-us/articles/207576365-Integrate-jobs-from-Personio-into-your-website-via-XML) |
| RSS / Atom | Accepts an authorized HTTPS feed. Rolling feeds may omit older openings. Set complete_snapshot only if absence is authoritative. [RSS](https://www.rssboard.org/rss-specification) · [Atom](https://www.rfc-editor.org/rfc/rfc4287) |
| Structured JSON | Accepts an authorized feed containing JobPosting objects or a JSON-LD graph. An authoritative full snapshot must be explicitly declared. [JobPosting schema](https://schema.org/JobPosting) |
| USAJOBS | Opt-in federal Search API. Set USAJOBS_API_KEY and USAJOBS_EMAIL in the environment before testing or enabling NASA. [Authentication](https://developer.usajobs.gov/guides/authentication) · [Search API](https://developer.usajobs.gov/tutorials/search-jobs) · [NASA Pathways](https://www.nasa.gov/careers/pathways/) |

## Manual coverage

- Workday remains manual where an employer-approved feed has not been verified. [Workday site terms](https://www.workday.com/en-us/legal/terms-of-use.html)
- Workable offers an account-authorized Jobs API and a network-wide XML feed. Downloading the entire network feed for each employer would be inefficient and would cover only openings syndicated to that feed. [API scopes](https://help.workable.com/hc/en-us/articles/115015785428-Generating-revoking-access-tokens-for-Workable-s-API) · [XML job feed](https://help.workable.com/hc/en-us/articles/4420464031767-Utilizing-the-XML-job-feed)
- Teamtailor, SAP SuccessFactors, iCIMS, and Oracle Recruiting remain manual where an employer-approved publication feed or suitable authorized API has not been verified. [Teamtailor API](https://docs.teamtailor.com/) · [SAP Recruiting](https://help.sap.com/docs/SAP_SUCCESSFACTORS_RECRUITING) · [iCIMS developer site](https://developer-community.icims.com/) · [Oracle Recruiting](https://docs.oracle.com/en/cloud/saas/talent-management/index.html)
- Use the employer's careers link to check candidate-facing alerts or talent communities. The directory marks unverified alert options as such.

## Add a source

1. Find the official careers page and evidence of the exact employer board or feed. Confirm that the intended read-only use is permitted.
2. Copy the appropriate entry from [the example source file](examples/sources.example.json). Start disabled and use a stable ID. Set employer_id to the same value on multiple feeds for one employer.
3. Add the metadata to config/sources.json. Preserve provider and slug values for existing boards so their records keep their stable IDs.
4. Run sources validate, sources verify with the source ID, and sources enable. An unexpected partial response or unavailable feed cannot pass verification. A documented rolling feed can verify successfully while remaining nonauthoritative for closures. Provide credentials in the environment where required.
5. The first completed scan or usable rolling feed establishes a silent baseline. Source tests and verification probes leave job records, AI, and notification queues alone.

## Implement an adapter

Register the provider with its documented endpoint, normalizer, and tests. Use the supplied reader for HTTPS, response-size limits, pacing, timeout, and retry behavior. Return a list of validated Job objects, including an empty list for a successful zero. Use PartialFeed for truncated or incomplete results. Validate stable IDs and trusted application links, cap paging, and avoid provider-supplied cross-host links. Conditional headers apply only when one response represents the full snapshot.

Cross-source identity uses an exact normalized application URL or an explicitly shared employer requisition with compatible title, location, and term. Provider IDs stay in their own namespace.
