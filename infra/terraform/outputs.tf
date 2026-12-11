output "cloud_run_service_url" {
  description = "HTTPS endpoint of the deployed Travel Rebooking Agent Cloud Run service."
  value       = google_cloud_run_v2_service.travel_rebooking_agent.uri
}

output "runtime_service_account_email" {
  description = "Least-privilege service account attached to Cloud Run."
  value       = google_service_account.agent_runtime.email
}

output "artifact_registry_repository" {
  description = "Artifact Registry repository URI for pushing agent container images."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.agent_repo.repository_id}"
}

output "secret_manager_secret_id" {
  description = "Secret Manager secret ID where API credentials should be populated out-of-band."
  value       = google_secret_manager_secret.gemini_api_key.secret_id
}
