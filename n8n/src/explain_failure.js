// Retries are over. Turn the last Gemini error into a code and message for the customer.
return [{ json: readGemini($input.first().json) }];
