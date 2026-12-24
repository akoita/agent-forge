/** Stands in for `agent-forge studio --ready-json`, for systems without WSL. Logs each start. */
import { appendFileSync } from "node:fs";
import { createServer } from "node:http";

const server = createServer((request, response) => {
  if (request.url === "/activity") {
    response.setHeader("content-type", "application/json");
    response.end(JSON.stringify({ running: request.headers.authorization === "Bearer t" ? 0 : 1 }));
  } else {
    response.setHeader("content-type", "text/html");
    response.end("<h1>Fake Studio</h1>");
  }
});
server.listen(0, "127.0.0.1", () => {
  appendFileSync(process.argv[2], "started\n");
  const url = `http://127.0.0.1:${server.address().port}`;
  console.log(JSON.stringify({ event: "agent-forge-studio-ready", connect_url: `${url}/#token=t` }));
});
process.stdin.resume().on("end", () => process.exit(0));
