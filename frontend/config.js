// The deployed API (sam deploy output "ApiUrl"). The local dev server serves its own copy under /api.
// Add ?api=live to a localhost URL to use the deployed API from the local page.
const LIVE_API = "https://84vfkh4jib.execute-api.ap-south-1.amazonaws.com";
const isLocal = ["localhost", "127.0.0.1"].includes(location.hostname);
window.WSH_API = isLocal && !location.search.includes("api=live") ? "/api" : LIVE_API;
