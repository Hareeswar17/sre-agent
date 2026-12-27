{{- define "shop.name" -}}
{{- .Chart.Name -}}
{{- end -}}

{{- define "shop.fullname" -}}
{{- .Release.Name -}}
{{- end -}}

{{- define "shop.labels" -}}
app: {{ include "shop.name" .root }}
version: {{ .root.Values.appVersion | default .root.Chart.AppVersion | quote }}
component: {{ .component | quote }}
app.kubernetes.io/name: {{ include "shop.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end -}}

{{- define "shop.selectorLabels" -}}
app: {{ include "shop.name" .root }}
component: {{ .component | quote }}
{{- end -}}
