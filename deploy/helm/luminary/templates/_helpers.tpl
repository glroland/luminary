{{- define "luminary.appName" -}}
{{- .Values.global.nameOverride | default "luminary" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "luminary.labels" -}}
app.kubernetes.io/name: {{ include "luminary.appName" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{/*
The one ServiceAccount both Deployments run as (created by the umbrella
chart's serviceaccount.yaml). Same formula in all three charts' helpers so
they agree without referencing each other.
*/}}
{{- define "luminary.serviceAccountName" -}}
{{- .Values.global.fullnameOverride | default (.Values.global.nameOverride | default "luminary") | trunc 63 | trimSuffix "-" -}}
{{- end -}}
