// Package the report with its evidence. The backend checks it again before accepting it.
const response = $input.first().json;
const answer = readGemini(response);
if (!answer.ok) return [{ json: answer }];
const { facts, sources, limitations, extract_models } = $('Verify facts').first().json;
const models = [...new Set([...extract_models, response.model])].filter(Boolean);
return [{ json: { ok: true, result: { execution_id: $execution.id, report: answer.value, sources, facts, limitations, models } } }];
