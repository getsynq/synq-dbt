package cmd

import (
	"os"

	"github.com/getsynq/synq-dbt/build"
	"github.com/getsynq/synq-dbt/dbt"
	"github.com/getsynq/synq-dbt/env"
	"github.com/getsynq/synq-dbt/synq"
	"github.com/sirupsen/logrus"
	"github.com/spf13/cobra"
)

var TokenFlag string
var DbtLogFile string

var uploadRunCmd = &cobra.Command{
	Use:   "synq_upload_artifacts",
	Short: "Uploads existing dbt artifacts to Coalesce Quality",
	Run: func(cmd *cobra.Command, args []string) {
		// Load configuration
		token, _, _ := env.Get(env.Token)
		if len(TokenFlag) > 0 {
			token = TokenFlag
		}
		if token == "" {
			logrus.Errorf("synq-dbt failed: missing %s variable or --token flag", env.Token)
			return
		}

		targetDirectory := dbt.ResolveTargetDir(nil)
		artifacts := dbt.CollectDbtArtifacts(targetDirectory)

		builder := synq.NewRequestBuilder().
			WithArtifacts(artifacts).
			WithEnvVars(collectEnvVars()).
			WithUploaderInfo(build.Version, build.Time).
			WithGitContext(cmd.Context(), ".")

		if len(DbtLogFile) > 0 {
			stdOut, _ := os.ReadFile(DbtLogFile)
			builder.WithStdOut(stdOut)
		}

		synq.UploadArtifacts(cmd.Context(), builder.Build(), token, targetDirectory)

		os.Exit(0)
	},
}

func init() {
	uploadRunCmd.Flags().StringVar(&TokenFlag, "token", "", "Coalesce Quality API token (default: "+env.Token+")")
	// --synq-token is the old name of --token. It stays for existing setups.
	uploadRunCmd.Flags().StringVar(&TokenFlag, "synq-token", "", "Old name of --token")
	_ = uploadRunCmd.Flags().MarkHidden("synq-token")
	uploadRunCmd.Flags().StringVar(&DbtLogFile, "dbt-log-file", "", "File with log output of dbt command")
}
