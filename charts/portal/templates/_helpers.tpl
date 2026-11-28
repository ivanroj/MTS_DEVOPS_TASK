{{- define "portal.labels" -}}
app.kubernetes.io/name: portal
app.kubernetes.io/component: observability
app.kubernetes.io/part-of: mts-devops
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "portal.url" -}}
http://{{ . }}
{{- end -}}
