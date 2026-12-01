#include "InstallWorkflow.h"

#include <cstdlib>
#include <iostream>

static void require(bool condition, const char *message)
{
    if (!condition) {
        std::cerr << message << '\n';
        std::exit(EXIT_FAILURE);
    }
}

int main()
{
    InstallWorkflow flow;
    require(!flow.beginConfiguration(), "Cannot configure before installing a target");
    require(!flow.canRestart(), "Cannot restart before creating the user");
    require(flow.canExit(), "The installer can be left before installation starts");
    require(flow.beginInstall(), "Installation must start from selection");
    require(!flow.beginInstall(), "Showing progress again must not reformat the disk");
    require(!flow.canChangePartitions(), "Partition navigation is locked once installation starts");
    require(!flow.canExit(), "The installer cannot be left while installation is running");
    require(flow.installationSucceeded(), "Successful installation enters account setup");
    require(flow.canEditUser(), "Account setup runs in the current live session");
    require(!flow.canExit(), "The mounted target cannot be abandoned during account setup");
    require(!flow.canRestart(), "Copy completion must never offer restart");
    require(!flow.configurationSucceeded(), "Cannot skip configuration");
    require(flow.beginConfiguration(), "Configuration may start after account entry");
    require(!flow.canExit(), "The installer cannot be left while configuring the target");
    require(flow.configurationFailed(), "Configuration failure must be recoverable");
    require(flow.canEditUser(), "A failed configuration allows editing user details");
    require(!flow.canRestart(), "A failed configuration must not report success");
    require(!flow.canExit(), "A recoverable configuration failure keeps the target mounted");
    require(!flow.beginInstall(), "Retrying configuration must never repeat partitioning");
    require(flow.beginConfiguration(), "Configuration can be retried");
    require(flow.configurationSucceeded(), "Finalization completes the installation");
    require(flow.canRestart(), "Only a configured, finalized target can be restarted");
    require(flow.canExit(), "A finalized target can be left for the live desktop");
    require(!flow.beginConfiguration(), "A completed installation cannot be configured twice");

    InstallWorkflow failed;
    require(failed.beginInstall() && failed.installationFailed(), "Installation error is recorded");
    require(!failed.canEditUser() && !failed.beginConfiguration(), "A failed copy cannot configure a target");
    require(!failed.canRestart(), "A failed installation cannot restart as a success");
    require(failed.canExit(), "A stopped installation can be left for the live desktop");
    std::cout << "Install workflow regression checks passed\n";
}
