// Keep the homepages that robots.txt allows.
const companies = $('List companies').all();
const allowed = $input.all().flatMap((item, i) => {
  const { key, website } = companies[i].json;
  const robots = robotsText(item.json);
  return robotsAllows(robots, splitUrl(website).path) ? [{ json: { key, url: website, robots } }] : [];
});
// n8n stops a branch that has no items, so pass a placeholder. Its fetch fails and is ignored later.
return allowed.length ? allowed : [{ json: { key: null, url: '' } }];
