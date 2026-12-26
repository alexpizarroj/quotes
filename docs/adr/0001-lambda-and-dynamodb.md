# Run the app on Lambda and DynamoDB

The app with accounts runs on AWS Lambda and keeps its data in DynamoDB. Cloudflare Workers with D1 needed fewer parts, and Supabase came with sign-in and Postgres, but learning Lambda and DynamoDB is a goal of the project and both cost next to nothing at this size.

## Consequences

- Every way of looking up data has to be planned in the table's keys. Text search and one-off reports are awkward.
- AWS has no switch that stops spending at a limit, so a budget alert is part of the setup.
