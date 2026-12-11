variable "project_id" {
  description = "Target Google Cloud Project ID where the Travel Rebooking Agent will be deployed."
  type        = string
}

variable "region" {
  description = "Primary Google Cloud region for Cloud Run, Artifact Registry, and Vertex AI."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service name for the Travel Rebooking Agent."
  type        = string
  default     = "travel-rebooking-agent"
}

variable "container_image" {
  description = "Container image URI stored in Artifact Registry (placeholder default until CI pushes)."
  type        = string
  default     = "us-central1-docker.pkg.dev/your-gcp-project-id-placeholder/travel-rebooking-agent/agent:latest"
}

variable "gemini_api_key_secret_id" {
  description = "Secret Manager secret ID storing the Gemini API key (value added out-of-band)."
  type        = string
  default     = "travel-rebooking-gemini-api-key"
}

variable "use_vertexai" {
  description = "Route Gemini model requests through Vertex AI instead of AI Studio API key."
  type        = bool
  default     = true
}
