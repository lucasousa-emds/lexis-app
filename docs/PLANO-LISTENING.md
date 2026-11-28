# Listening — decisão do produto e próxima etapa

Decisão do usuário em 28/11/2026. Implementar depois da separação estrutural da navegação; não alterar a lógica pedagógica nesta etapa.

## Navegação aprovada (opção A)
- Estudar: Vocabulário, Listening e Imersão.
- Biblioteca: importação e organização de materiais, separadas das telas de prática.
- Anki e Progresso permanecem na navegação principal.
- Estudar deve lembrar o último modo usado.

## Objetivo futuro do Listening
Treinar reconhecimento auditivo do que o usuário já conhece, não ensinar vocabulário. Não reconhecer uma expressão na fala não significa desconhecer seu significado.

### Requisitos acordados
- Dificuldades de listening devem formar uma fila própria de trechos de áudio, não uma lista automática de palavras desconhecidas no vocabulário.
- Preservar áudio, contexto, identificação da mídia e limites de início/fim de cada trecho.
- Repetir trechos difíceis até o usuário conseguir entendê-los.
- Oferecer ouvir novamente, reduzir velocidade e consultar transcrição como apoios.
- Distinguir compreensão com apoio de reconhecimento independente; repetir em outra rodada, sem transcrição e em velocidade normal, antes de considerar domínio.
- Manter conhecimento lexical e compreensão auditiva independentes.
- Envio de palavra realmente desconhecida para Vocabulário deve ser opcional e explícito, nunca automático.
- Não alterar nem apagar dados históricos ao migrar. Mapear primeiro os efeitos atuais de avaliação, gaps e exportação para Anki.

### Pontos para decidir na próxima implementação
- Critério de domínio, frequência e ordem das revisões.
- Uso de Entendi/Não entendi versus ditado como exercício opcional.
- Persistência dos trechos e tratamento de arquivos locais indisponíveis após recarga.
- Migração dos registros antigos sem reinterpretar automaticamente conhecimento lexical.

## Escopo desta etapa
Somente organização de navegação e posicionamento dos controles. O comportamento atual de avaliação, geração de gaps e integração Anki ainda existe e deve ser auditado/modificado na próxima etapa descrita acima.
