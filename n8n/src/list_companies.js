// One item per company that has a website.
const body = $('Webhook').first().json.body;
const companies = [body.company, ...body.competitors];
return companies
  .map((company, i) => ({ key: COMPANY_KEYS[i], name: company.name, website: company.website }))
  .filter((company) => company.website)
  .map((company) => ({ json: { ...company, robots_url: splitUrl(company.website).origin + '/robots.txt' } }));
