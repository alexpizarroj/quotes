# Sign in with Google through Cognito

People sign in with Google through Amazon Cognito instead of the app talking to Google directly. Going direct needs fewer AWS resources, but Cognito handles the exchange with Google, and learning it is a goal of the project.

## Consequences

- Accounts are stored under Cognito's user ids. Replacing Cognito, or its user pool, means moving every account to a new id.
