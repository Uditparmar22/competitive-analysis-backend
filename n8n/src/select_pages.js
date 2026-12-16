// Choose a few useful pages linked from each homepage.
const homepages = $('Select homepages').all();
const pages = $input.all().flatMap((item, i) => {
  const { key, url, robots } = homepages[i].json;
  if (!key || !readPage(item.json)) return [];
  return pickLinks(String(item.json.data), url, (path) => robotsAllows(robots, path)).map((link) => ({ json: { key, url: link } }));
});
return pages.length ? pages : [{ json: { key: null, url: '' } }];
